import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import semantic_search, workflow_store
from app.main import app

BASE = "/api/repositories/acme/app"
COMMIT = "a" * 40
TREE = "b" * 40
BLOB = "c" * 40


@pytest.fixture(autouse=True)
def clear_jobs(monkeypatch, tmp_path):
    semantic_search.jobs.clear()
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    yield
    semantic_search.jobs.clear()


def vector(index):
    result = [0.0] * semantic_search.VECTOR_SIZE
    result[index] = 1.0
    return semantic_search._embedding_bytes(result)


def stub_github(monkeypatch, fail_tree=False):
    async def token(request):
        return None

    async def github(path, params=None, token=None):
        if path == "/repos/acme/app":
            return {
                "name": "app", "full_name": "acme/app", "description": None,
                "html_url": "https://github.com/acme/app", "private": True,
                "default_branch": "main",
            }
        if path.endswith("/commits/main"):
            return {"sha": COMMIT, "commit": {"tree": {"sha": TREE}}}
        if path.endswith(f"/git/trees/{TREE}"):
            if fail_tree:
                raise HTTPException(status_code=429, detail="GitHub API rate limit reached.")
            return {
                "tree": [
                    {"path": "auth.py", "size": 20, "type": "blob", "mode": "100644", "sha": BLOB},
                    {"path": "cart.py", "size": 20, "type": "blob", "mode": "100644", "sha": BLOB},
                    {"path": "config.py", "size": 20, "type": "blob", "mode": "100644", "sha": BLOB},
                    {"path": "link.py", "size": 20, "type": "blob", "mode": "120000", "sha": BLOB},
                ],
                "truncated": False,
            }
        raise AssertionError(path)

    async def read(owner, repo, branch, path, token, expected_sha=None):
        assert branch == COMMIT
        assert expected_sha == BLOB
        if path == "config.py":
            raise HTTPException(status_code=422, detail="File contains a credential.")
        return "verify login\n" if path == "auth.py" else "calculate totals\n"

    async def access(request, owner, repo):
        assert (owner, repo) == ("acme", "app")

    monkeypatch.setattr(semantic_search, "get_installation_access_token", token)
    monkeypatch.setattr(semantic_search, "github_get", github)
    monkeypatch.setattr(semantic_search, "_read_source_file", read)
    monkeypatch.setattr(semantic_search, "_repository_access", access)


def wait_for_job(client, job_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = client.get(f"{BASE}/semantic-index/jobs/{job_id}").json()
        if result["status"] != "indexing":
            return result
        time.sleep(0.01)
    pytest.fail("Index job did not finish.")


def test_index_search_and_delete_use_a_pinned_snapshot(monkeypatch):
    stub_github(monkeypatch)
    monkeypatch.setattr(
        semantic_search, "_embed_passages",
        lambda chunks: [vector(0 if chunk["path"] == "auth.py" else 1) for chunk in chunks],
    )
    monkeypatch.setattr(semantic_search, "_embed_query", lambda query: vector(0))
    with TestClient(app) as client:
        response = client.post(f"{BASE}/semantic-index")
        assert response.status_code == 200
        result = wait_for_job(client, response.json()["id"])
        assert result["status"] == "complete", result
        assert result["index"]["commit_sha"] == COMMIT
        assert result["index"]["files_indexed"] == 2
        assert result["index"]["files_skipped"] == 1
        assert result["index"]["chunks_indexed"] == 2
        found = client.post(f"{BASE}/semantic-search", json={"query": "user login"}).json()
        assert found["matches"][0]["path"] == "auth.py"
        assert found["matches"][0]["line"] == 1
        assert found["index"]["commit_sha"] == COMMIT
        assert client.delete(f"{BASE}/semantic-index").status_code == 200
        assert client.get(f"{BASE}/semantic-index").json() is None
        assert client.post(f"{BASE}/semantic-search", json={"query": "login"}).status_code == 404


def test_failed_reindex_preserves_existing_index(monkeypatch):
    workflow_store.save_semantic_index(
        "acme/app", COMMIT, semantic_search.MODEL_NAME, 1, 0, False,
        [{"path": "old.py", "line": 1, "content": "old", "embedding": vector(0)}],
    )
    stub_github(monkeypatch, fail_tree=True)
    with TestClient(app) as client:
        job = client.post(f"{BASE}/semantic-index").json()
        result = wait_for_job(client, job["id"])
        assert result["status"] == "error"
        assert "rate limit" in result["message"]
        assert client.get(f"{BASE}/semantic-index").json()["files_indexed"] == 1
        assert workflow_store.get_semantic_chunks("acme/app")[1][0]["path"] == "old.py"


def test_private_index_requires_current_repository_access(monkeypatch):
    workflow_store.save_semantic_index(
        "acme/app", COMMIT, semantic_search.MODEL_NAME, 1, 0, False,
        [{"path": "private.py", "line": 1, "content": "private", "embedding": vector(0)}],
    )

    async def deny(request, owner, repo):
        raise HTTPException(status_code=404, detail="GitHub resource not found.")

    monkeypatch.setattr(semantic_search, "_repository_access", deny)
    with TestClient(app) as client:
        assert client.get(f"{BASE}/semantic-index").status_code == 404
        assert client.post(f"{BASE}/semantic-search", json={"query": "private"}).status_code == 404
        assert client.delete(f"{BASE}/semantic-index").status_code == 404
    assert workflow_store.get_semantic_index("acme/app") is not None


def test_chunks_are_bounded_and_keep_line_numbers():
    chunks = semantic_search._chunks("file.py", "first\n" + "x" * 900 + "\nend\n")
    assert len(chunks) == 2
    assert chunks[0]["line"] == 1
    assert chunks[1]["line"] == 2
    assert all(len(chunk["content"]) <= semantic_search.CHUNK_CHARS for chunk in chunks)
    assert "".join(chunk["content"] for chunk in chunks) == "first\n" + "x" * 900 + "\nend\n"


@pytest.mark.parametrize("values", [[0.0] * 384, [float("nan")] * 384, [1.0]])
def test_invalid_embedding_vectors_are_rejected(values):
    with pytest.raises(ValueError):
        semantic_search._embedding_bytes(values)


def test_index_reports_chunk_truncation(monkeypatch):
    stub_github(monkeypatch)
    monkeypatch.setattr(semantic_search, "MAX_CHUNKS", 1)

    async def read(owner, repo, branch, path, token, expected_sha=None):
        return "x" * 700

    monkeypatch.setattr(semantic_search, "_read_source_file", read)
    monkeypatch.setattr(semantic_search, "_embed_passages", lambda chunks: [vector(0) for _ in chunks])
    with TestClient(app) as client:
        job = client.post(f"{BASE}/semantic-index").json()
        result = wait_for_job(client, job["id"])
        assert result["status"] == "complete", result
        assert result["index"]["truncated"] is True
        assert result["index"]["chunks_indexed"] == 1
