import asyncio

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import sandbox_jobs, workflow_store
from app.main import app
from test_validation_agents import save_plan_and_proposal

BASE = "/api/repositories/acme/app/issues/42/sandbox/runs"


@pytest.fixture(autouse=True)
def clear_queue():
    sandbox_jobs.jobs.clear()
    sandbox_jobs.access_sessions.clear()
    sandbox_jobs.worker_seen = None
    yield
    sandbox_jobs.jobs.clear()
    sandbox_jobs.access_sessions.clear()
    sandbox_jobs.worker_seen = None


def test_worker_claim_and_result_require_secret(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("x" * 40)
    monkeypatch.setenv("FORGE_SANDBOX_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("FORGE_SANDBOX_USER_TOKEN_FILE", str(token_file))
    client = TestClient(app)
    assert client.post(BASE, json={"proposal_id": "proposal-1"}).status_code == 403
    assert client.post("/api/sandbox/unlock", json={"code": "y" * 40}).status_code == 401
    assert client.post("/api/sandbox/unlock", json={"code": "x" * 40}).status_code == 200
    assert client.get("/api/sandbox/status").json()["unlocked"] is True
    assert client.post("/api/sandbox/worker/claim").status_code == 401
    assert client.get("/api/sandbox/status").json()["worker_online"] is False
    assert client.post("/api/sandbox/worker/claim", headers={"X-Forge-Worker-Token": "x" * 40}).json() is None
    assert client.get("/api/sandbox/status").json()["worker_online"] is True


def test_run_lifecycle_and_stale_result(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    token_file = tmp_path / "token"
    token_file.write_text("x" * 40)
    monkeypatch.setenv("FORGE_SANDBOX_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("FORGE_SANDBOX_USER_TOKEN_FILE", str(token_file))
    save_plan_and_proposal()

    async def github(path, token=None):
        return {"sha": "a" * 40} if "/commits/" in path else {"default_branch": "main"}

    async def snapshot(owner, repo, sha, token):
        assert sha == "a" * 40
        return b"snapshot"

    async def access_token(request):
        return None

    monkeypatch.setattr(sandbox_jobs, "github_get", github)
    monkeypatch.setattr(sandbox_jobs, "_snapshot", snapshot)
    monkeypatch.setattr(sandbox_jobs, "get_installation_access_token", access_token)
    client = TestClient(app)
    headers = {"X-Forge-Worker-Token": "x" * 40}
    client.post("/api/sandbox/worker/claim", headers=headers)
    assert client.post("/api/sandbox/unlock", json={"code": "x" * 40}).status_code == 200
    created = client.post(BASE, json={"proposal_id": "proposal-1"})
    assert created.status_code == 200
    job_id = created.json()["id"]
    assert client.post(BASE, json={"proposal_id": "proposal-1"}).status_code == 409
    assert client.get(f"{BASE}/{job_id}").json()["status"] == "queued"
    claimed = client.post("/api/sandbox/worker/claim", headers=headers).json()
    assert claimed["id"] == job_id
    assert "snapshot" not in sandbox_jobs.jobs[job_id]
    assert client.post(
        f"/api/sandbox/worker/runs/{job_id}/result",
        headers=headers,
        json={"status": "passed", "output": "1 passed"},
    ).status_code == 200
    result = client.get(f"{BASE}/{job_id}").json()
    assert result["status"] == "passed"
    assert result["commit_sha"] == "a" * 40
    assert not result["stale"]
    save_plan_and_proposal()
    assert client.get(f"{BASE}/{job_id}").json()["stale"]


def test_snapshot_rejects_redirect_to_untrusted_host(monkeypatch):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.example/archive"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        sandbox_jobs.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs),
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(sandbox_jobs._snapshot("acme", "app", "a" * 40, "secret"))
    assert exc.value.status_code == 502
    assert len(requests) == 1


def test_sandbox_uses_proposals_recorded_base(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    token_file = tmp_path / "token"
    token_file.write_text("x" * 40)
    monkeypatch.setenv("FORGE_SANDBOX_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("FORGE_SANDBOX_USER_TOKEN_FILE", str(token_file))
    plan = save_plan_and_proposal()
    workflow_store.save_code_proposal(
        proposal_id="pinned-proposal", repository_full_name="acme/app", issue_number=42,
        file_paths=["src/app.py"], diff="diff", expected_plan_updated_at=plan["updated_at"],
        base_commit_sha="b" * 40, file_shas={"src/app.py": "c" * 40},
    )

    async def github(path, token=None):
        assert path == "/repos/acme/app"
        return {"default_branch": "main"}

    async def snapshot(owner, repo, sha, token):
        assert sha == "b" * 40
        return b"snapshot"

    async def token(request):
        return None

    monkeypatch.setattr(sandbox_jobs, "github_get", github)
    monkeypatch.setattr(sandbox_jobs, "_snapshot", snapshot)
    monkeypatch.setattr(sandbox_jobs, "get_installation_access_token", token)
    with TestClient(app) as client:
        client.post("/api/sandbox/worker/claim", headers={"X-Forge-Worker-Token": "x" * 40})
        client.post("/api/sandbox/unlock", json={"code": "x" * 40})
        created = client.post(BASE, json={"proposal_id": "pinned-proposal"})
        assert created.status_code == 200
        result = client.get(f"{BASE}/{created.json()['id']}").json()
        assert result["commit_sha"] == "b" * 40
        assert result["proposal_base_verified"] is True
