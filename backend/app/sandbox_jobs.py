import asyncio
import base64
import os
import re
import secrets
import time
import uuid
from typing import Literal, Optional
from urllib.parse import quote, urljoin, urlsplit

import httpx
from fastapi import APIRouter, Header, HTTPException, Path, Request, Response
from pydantic import BaseModel, constr

from app.github_app import SESSION_COOKIE, get_installation_access_token
from app.github_client import github_get
from app.routes import GITHUB_SEGMENT_PATTERN
from app.validation_agents import _current_proposal

router = APIRouter(prefix="/api")
MAX_ARCHIVE_BYTES = 12 * 1024 * 1024
MAX_OUTPUT_CHARS = 64_000
WORKER_ONLINE_SECONDS = 15
JOB_TTL_SECONDS = 3600
ACCESS_TTL_SECONDS = 12 * 3600
ACCESS_COOKIE = "forge_sandbox_access"
jobs: dict[str, dict] = {}
access_sessions: dict[str, float] = {}
worker_seen: Optional[float] = None
queue_lock = asyncio.Lock()


def _worker_online() -> bool:
    return worker_seen is not None and time.monotonic() - worker_seen < WORKER_ONLINE_SECONDS


class RunRequest(BaseModel):
    proposal_id: constr(min_length=1, max_length=100)


class WorkerResult(BaseModel):
    status: Literal["passed", "failed", "no_tests", "rejected", "timeout", "error"]
    output: constr(max_length=MAX_OUTPUT_CHARS)


class UnlockRequest(BaseModel):
    code: constr(min_length=32, max_length=128)


def _check_token(token: Optional[str], env_name: str) -> None:
    filename = os.getenv(env_name, "")
    try:
        with open(filename, encoding="ascii") as source:
            expected = source.read(256).strip()
    except (OSError, UnicodeError):
        raise HTTPException(status_code=503, detail="Sandbox worker is not configured.")
    if len(expected) < 32 or token is None or not secrets.compare_digest(expected.encode(), token.encode()):
        raise HTTPException(status_code=401, detail="Invalid sandbox credentials.")


def _access_allowed(request: Request) -> bool:
    now = time.monotonic()
    for session, expiry in list(access_sessions.items()):
        if expiry <= now:
            del access_sessions[session]
    return request.cookies.get(ACCESS_COOKIE, "") in access_sessions


def _prune_jobs() -> None:
    now = time.monotonic()
    for job_id, job in list(jobs.items()):
        if now - job["created_monotonic"] > JOB_TTL_SECONDS:
            del jobs[job_id]
        elif (
            job["status"] == "queued" and now - job["queued_monotonic"] > 45
            or job["status"] == "running" and now - job["started_monotonic"] > 180
        ):
            job.update(status="error", output="The sandbox worker did not report a result.")
            job.pop("snapshot", None)
            job.pop("diff", None)


async def _snapshot(owner: str, repo: str, sha: str, token: Optional[str]) -> bytes:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "autonomous-software-engineer",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"https://api.github.com/repos/{owner}/{repo}/tarball/{sha}"
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            response = await client.get(url, headers=headers)
            if response.status_code != 302:
                raise HTTPException(status_code=502, detail="GitHub could not provide the repository snapshot.")
            location = response.headers.get("location")
            if not location:
                raise HTTPException(status_code=502, detail="GitHub returned an invalid snapshot redirect.")
            target = urlsplit(urljoin(url, location))
            expected_path = f"/{owner}/{repo}/legacy.tar.gz/{sha}".lower()
            if (
                target.scheme != "https"
                or target.hostname != "codeload.github.com"
                or target.port not in (None, 443)
                or target.username is not None
                or target.password is not None
                or target.fragment
                or target.path.lower() != expected_path
            ):
                raise HTTPException(status_code=502, detail="GitHub returned an unsafe snapshot redirect.")
            async with client.stream("GET", target.geturl(), headers=headers) as archive:
                if archive.status_code != 200:
                    raise HTTPException(status_code=502, detail="GitHub denied the repository snapshot download.")
                content_length = archive.headers.get("content-length", "")
                if content_length.isdigit() and int(content_length) > MAX_ARCHIVE_BYTES:
                    raise HTTPException(status_code=413, detail="The repository snapshot is too large.")
                data = bytearray()
                async for chunk in archive.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_ARCHIVE_BYTES:
                        raise HTTPException(status_code=413, detail="The repository snapshot is too large.")
                return bytes(data)
    except (httpx.RequestError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Unable to download the GitHub snapshot.") from exc


@router.get("/sandbox/status")
async def sandbox_status(request: Request) -> dict:
    return {
        "worker_online": _worker_online(),
        "unlocked": _access_allowed(request),
    }


@router.post("/sandbox/unlock")
async def unlock_sandbox(payload: UnlockRequest, response: Response) -> dict:
    _check_token(payload.code, "FORGE_SANDBOX_USER_TOKEN_FILE")
    session = secrets.token_urlsafe(32)
    access_sessions[session] = time.monotonic() + ACCESS_TTL_SECONDS
    response.set_cookie(
        ACCESS_COOKIE, session, max_age=ACCESS_TTL_SECONDS, httponly=True,
        samesite="strict", secure=False, path="/api",
    )
    return {"unlocked": True}


@router.post("/repositories/{owner}/{repo}/issues/{issue_number}/sandbox/runs")
async def start_run(
    payload: RunRequest,
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
    issue_number: int = Path(ge=1),
) -> dict:
    if not _access_allowed(request):
        raise HTTPException(status_code=403, detail="Unlock sandbox execution in this browser first.")
    plan, proposal = _current_proposal(owner, repo, issue_number)
    if proposal["proposal_id"] != payload.proposal_id:
        raise HTTPException(status_code=409, detail="The proposal changed. Reload and try again.")
    if not _worker_online():
        raise HTTPException(status_code=503, detail="The local sandbox worker is not running.")
    async with queue_lock:
        _prune_jobs()
        if any(job["status"] in ("preparing", "queued", "running") for job in jobs.values()):
            raise HTTPException(status_code=409, detail="Another sandbox run is already in progress.")
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "owner": owner,
            "repo": repo,
            "issue_number": issue_number,
            "proposal_id": payload.proposal_id,
            "plan_updated_at": plan["updated_at"],
            "session": request.cookies.get(SESSION_COOKIE),
            "status": "preparing",
            "created_monotonic": time.monotonic(),
        }
        jobs[job_id] = job
    try:
        token = await get_installation_access_token(request)
        metadata = await github_get(f"/repos/{owner}/{repo}", token=token)
        branch = metadata.get("default_branch") if isinstance(metadata, dict) else None
        if not isinstance(branch, str) or not branch:
            raise HTTPException(status_code=502, detail="GitHub returned an invalid default branch.")
        sha = proposal.get("base_commit_sha")
        base_verified = sha is not None
        if sha is None:
            commit = await github_get(f"/repos/{owner}/{repo}/commits/{quote(branch, safe='')}", token=token)
            sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            raise HTTPException(status_code=502, detail="GitHub returned an invalid commit.")
        snapshot = await _snapshot(owner, repo, sha, token)
        current_plan, current_proposal = _current_proposal(owner, repo, issue_number)
        if current_proposal["proposal_id"] != payload.proposal_id or current_plan["updated_at"] != plan["updated_at"]:
            raise HTTPException(status_code=409, detail="The plan or proposal changed. Reload and try again.")
        job.update(status="queued", queued_monotonic=time.monotonic(), commit_sha=sha, proposal_base_verified=base_verified, snapshot=snapshot, diff=proposal["diff"])
    finally:
        if job["status"] == "preparing":
            jobs.pop(job_id, None)
    return {"id": job_id}


@router.get("/repositories/{owner}/{repo}/issues/{issue_number}/sandbox/runs/{job_id}")
async def read_run(request: Request, owner: str, repo: str, issue_number: int, job_id: str) -> dict:
    _prune_jobs()
    job = jobs.get(job_id)
    session = request.cookies.get(SESSION_COOKIE)
    if (
        job is None
        or job["owner"].lower() != owner.lower()
        or job["repo"].lower() != repo.lower()
        or job["issue_number"] != issue_number
        or job["session"] != session
    ):
        raise HTTPException(status_code=404, detail="Sandbox run not found.")
    try:
        plan, proposal = _current_proposal(owner, repo, issue_number)
        stale = proposal["proposal_id"] != job["proposal_id"] or plan["updated_at"] != job["plan_updated_at"]
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        stale = True
    return {
        "id": job_id,
        "proposal_id": job["proposal_id"],
        "status": job["status"],
        "commit_sha": job.get("commit_sha"),
        "proposal_base_verified": job.get("proposal_base_verified", False),
        "output": job.get("output"),
        "stale": stale,
    }


@router.post("/sandbox/worker/claim")
async def claim_run(x_forge_worker_token: Optional[str] = Header(default=None)) -> Optional[dict]:
    global worker_seen
    _check_token(x_forge_worker_token, "FORGE_SANDBOX_TOKEN_FILE")
    worker_seen = time.monotonic()
    async with queue_lock:
        _prune_jobs()
        for job in jobs.values():
            if job["status"] == "queued":
                try:
                    plan, proposal = _current_proposal(job["owner"], job["repo"], job["issue_number"])
                    current = proposal["proposal_id"] == job["proposal_id"] and plan["updated_at"] == job["plan_updated_at"]
                except HTTPException as exc:
                    if exc.status_code != 409:
                        raise
                    current = False
                if not current:
                    job.update(status="rejected", output="The plan or proposal changed before execution.")
                    job.pop("snapshot", None)
                    job.pop("diff", None)
                    continue
                job.update(status="running", started_monotonic=time.monotonic())
                return {
                    "id": job["id"],
                    "snapshot": base64.b64encode(job.pop("snapshot")).decode("ascii"),
                    "diff": job.pop("diff"),
                }
    return None


@router.post("/sandbox/worker/runs/{job_id}/result")
async def finish_run(
    job_id: str, result: WorkerResult, x_forge_worker_token: Optional[str] = Header(default=None)
) -> dict:
    _check_token(x_forge_worker_token, "FORGE_SANDBOX_TOKEN_FILE")
    job = jobs.get(job_id)
    if job is None or job["status"] != "running":
        raise HTTPException(status_code=409, detail="Sandbox run is no longer active.")
    job.update(status=result.status, output=result.output)
    return {"saved": True}
