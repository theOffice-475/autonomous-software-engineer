import asyncio
import logging
import math
import re
import struct
import threading
import time
import uuid
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, ValidationError, constr

from app.code_generation import _is_safe_source_path, _read_source_file, _repository_access
from app.github_app import SESSION_COOKIE, get_installation_access_token
from app.github_client import github_get
from app.routes import GITHUB_SEGMENT_PATTERN, RepositorySummary
from app.workflow_store import (
    delete_semantic_index,
    get_semantic_chunks,
    get_semantic_index,
    save_semantic_index,
)

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)
MODEL_NAME = "BAAI/bge-small-en-v1.5"
VECTOR_SIZE = 384
MAX_FILES = 25
MAX_CHUNKS = 200
CHUNK_CHARS = 600
JOB_TTL_SECONDS = 3600
jobs: dict[str, dict] = {}
background_tasks: set[asyncio.Task] = set()
model = None
model_lock = threading.Lock()


class SearchRequest(BaseModel):
    query: constr(min_length=1, max_length=200)


def _chunks(path: str, text: str) -> list[dict]:
    result = []
    current = ""
    first_line = 1
    for line_number, line in enumerate(text.splitlines(keepends=True), start=1):
        while line:
            if not current:
                first_line = line_number
            length = min(CHUNK_CHARS - len(current), len(line))
            current += line[:length]
            line = line[length:]
            if len(current) == CHUNK_CHARS:
                if current.strip():
                    result.append({"path": path, "line": first_line, "content": current})
                current = ""
    if current.strip():
        result.append({"path": path, "line": first_line, "content": current})
    return result


def _embedding_bytes(vector) -> bytes:
    values = [float(value) for value in vector]
    if len(values) != VECTOR_SIZE or any(not math.isfinite(value) for value in values):
        raise ValueError("The embedding model produced an invalid vector.")
    length = math.sqrt(sum(value * value for value in values))
    if not math.isfinite(length) or length == 0:
        raise ValueError("The embedding model produced an invalid vector.")
    return struct.pack(f"<{VECTOR_SIZE}f", *(value / length for value in values))


def _get_model():
    global model
    if model is None:
        from fastembed import TextEmbedding

        model = TextEmbedding(model_name=MODEL_NAME, threads=2)
    return model


def _embed_passages(chunks: list[dict]) -> list[bytes]:
    with model_lock:
        vectors = list(_get_model().passage_embed(
            [f"{chunk['path']}\n{chunk['content']}" for chunk in chunks],
            batch_size=16,
        ))
    if len(vectors) != len(chunks):
        raise ValueError("The embedding model returned an unexpected number of vectors.")
    return [_embedding_bytes(vector) for vector in vectors]


def _embed_query(query: str) -> bytes:
    with model_lock:
        vectors = list(_get_model().query_embed(query))
    if len(vectors) != 1:
        raise ValueError("The embedding model returned an unexpected number of vectors.")
    return _embedding_bytes(vectors[0])


def _prune_jobs() -> None:
    now = time.monotonic()
    for job_id, job in list(jobs.items()):
        if job["status"] != "indexing" and now - job["created_monotonic"] > JOB_TTL_SECONDS:
            del jobs[job_id]


async def _build_index(job: dict, repository: RepositorySummary, token: Optional[str]) -> None:
    owner, repo = job["owner"], job["repo"]
    try:
        commit = await github_get(
            f"/repos/{owner}/{repo}/commits/{quote(repository.default_branch, safe='')}", token=token
        )
        sha = commit.get("sha") if isinstance(commit, dict) else None
        commit_data = commit.get("commit") if isinstance(commit, dict) else None
        tree_info = commit_data.get("tree") if isinstance(commit_data, dict) else None
        tree_sha = tree_info.get("sha") if isinstance(tree_info, dict) else None
        if not all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}", value) for value in (sha, tree_sha)):
            raise HTTPException(status_code=502, detail="GitHub returned an invalid commit or tree.")
        tree = await github_get(
            f"/repos/{owner}/{repo}/git/trees/{tree_sha}",
            params={"recursive": 1},
            token=token,
        )
        entries = tree.get("tree") if isinstance(tree, dict) else None
        if not isinstance(entries, list) or any(not isinstance(item, dict) for item in entries):
            raise HTTPException(status_code=502, detail="GitHub returned an invalid repository tree.")
        files = sorted(
            (
                item for item in entries
                if item.get("type") == "blob"
                and item.get("mode") in ("100644", "100755")
                and isinstance(item.get("path"), str)
                and isinstance(item.get("size"), int)
                and isinstance(item.get("sha"), str)
                and re.fullmatch(r"[a-f0-9]{40}", item["sha"])
                and _is_safe_source_path(item["path"], item["size"])
            ),
            key=lambda item: item["path"].lower(),
        )
        truncated = bool(tree.get("truncated")) or len(files) > MAX_FILES
        chunks = []
        indexed = 0
        skipped = 0
        for item in files[:MAX_FILES]:
            job["message"] = f"Reading file {indexed + skipped + 1} of {min(len(files), MAX_FILES)}."
            try:
                content = await _read_source_file(
                    owner, repo, sha, item["path"], token, expected_sha=item["sha"]
                )
            except HTTPException as exc:
                if exc.status_code != 422:
                    raise
                skipped += 1
                continue
            file_chunks = _chunks(item["path"], content)
            if not file_chunks:
                skipped += 1
                continue
            available = MAX_CHUNKS - len(chunks)
            chunks.extend(file_chunks[:available])
            indexed += 1
            if len(file_chunks) > available or (len(chunks) == MAX_CHUNKS and indexed + skipped < min(len(files), MAX_FILES)):
                truncated = True
                break
        if not chunks:
            raise HTTPException(status_code=422, detail="No eligible source content was available to index.")
        job["message"] = "Loading the local model and embedding source. The first run downloads the model."
        embeddings = await asyncio.to_thread(_embed_passages, chunks)
        for chunk, embedding in zip(chunks, embeddings):
            chunk["embedding"] = embedding
        metadata = save_semantic_index(
            f"{owner}/{repo}", sha, MODEL_NAME, indexed, skipped, truncated, chunks
        )
        job.update(status="complete", message="Index is ready.", index=metadata)
    except HTTPException as exc:
        job.update(status="error", message=str(exc.detail))
    except Exception as exc:
        logger.error("Semantic indexing failed: %s", type(exc).__name__)
        job.update(status="error", message="Local indexing failed. Check model download, disk space, and API logs.")


@router.get("/repositories/{owner}/{repo}/semantic-index")
async def read_index(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
) -> Optional[dict]:
    await _repository_access(request, owner, repo)
    return get_semantic_index(f"{owner}/{repo}")


@router.post("/repositories/{owner}/{repo}/semantic-index")
async def start_index(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
) -> dict:
    _prune_jobs()
    if any(job["status"] == "indexing" for job in jobs.values()):
        raise HTTPException(status_code=409, detail="Another semantic index is already being built.")
    token = await get_installation_access_token(request)
    result = await github_get(f"/repos/{owner}/{repo}", token=token)
    try:
        repository = RepositorySummary.model_validate(result)
    except ValidationError as exc:
        raise HTTPException(status_code=502, detail="GitHub returned an invalid repository.") from exc
    if any(job["status"] == "indexing" for job in jobs.values()):
        raise HTTPException(status_code=409, detail="Another semantic index is already being built.")
    job_id = uuid.uuid4().hex
    job = {
        "id": job_id, "owner": owner, "repo": repo,
        "session": request.cookies.get(SESSION_COOKIE),
        "status": "indexing", "message": "Preparing repository snapshot.",
        "created_monotonic": time.monotonic(),
    }
    jobs[job_id] = job
    task = asyncio.create_task(_build_index(job, repository, token))
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return {"id": job_id}


@router.get("/repositories/{owner}/{repo}/semantic-index/jobs/{job_id}")
async def read_index_job(request: Request, owner: str, repo: str, job_id: str) -> dict:
    _prune_jobs()
    job = jobs.get(job_id)
    if (
        job is None
        or job["owner"].lower() != owner.lower()
        or job["repo"].lower() != repo.lower()
        or job["session"] != request.cookies.get(SESSION_COOKIE)
    ):
        raise HTTPException(status_code=404, detail="Semantic indexing job not found.")
    return {"id": job_id, "status": job["status"], "message": job["message"], "index": job.get("index")}


@router.delete("/repositories/{owner}/{repo}/semantic-index")
async def remove_index(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
) -> dict:
    await _repository_access(request, owner, repo)
    if any(
        job["status"] == "indexing" and job["owner"].lower() == owner.lower() and job["repo"].lower() == repo.lower()
        for job in jobs.values()
    ):
        raise HTTPException(status_code=409, detail="Wait for indexing to finish before deleting it.")
    delete_semantic_index(f"{owner}/{repo}")
    return {"deleted": True}


@router.post("/repositories/{owner}/{repo}/semantic-search")
async def search_index(
    payload: SearchRequest,
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
) -> dict:
    if not payload.query.strip():
        raise HTTPException(status_code=422, detail="Enter a semantic search query.")
    await _repository_access(request, owner, repo)
    metadata, chunks = get_semantic_chunks(f"{owner}/{repo}")
    if metadata is None:
        raise HTTPException(status_code=404, detail="Build an index for this repository first.")
    if metadata["model_name"] != MODEL_NAME:
        raise HTTPException(status_code=409, detail="The embedding model changed. Rebuild the index.")
    try:
        query = struct.unpack(f"<{VECTOR_SIZE}f", await asyncio.to_thread(_embed_query, payload.query.strip()))
        ranked = []
        for chunk in chunks:
            vector = struct.unpack(f"<{VECTOR_SIZE}f", chunk["embedding"])
            score = sum(left * right for left, right in zip(query, vector))
            if not math.isfinite(score):
                raise ValueError("Invalid stored embedding.")
            ranked.append({
                "path": chunk["path"], "line": chunk["line"],
                "excerpt": chunk["content"][:400], "score": round(max(-1.0, min(1.0, score)), 4),
            })
    except (ValueError, TypeError, struct.error) as exc:
        raise HTTPException(status_code=500, detail="The local index or embedding model is invalid; rebuild the index.") from exc
    except Exception as exc:
        logger.error("Semantic search failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="The local embedding model could not run. Check API logs.") from exc
    ranked.sort(key=lambda result: result["score"], reverse=True)
    return {"index": metadata, "matches": ranked[:5]}
