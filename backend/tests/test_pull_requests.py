import base64
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import code_generation, github_app, pull_requests, workflow_store
from app.main import app

BASE = "/api/repositories/acme/app/issues/42/draft-pr"
COMMIT = "a" * 40
TREE = "b" * 40
BLOB = "c" * 40
NEW_BLOB = "d" * 40
NEW_TREE = "e" * 40
NEW_COMMIT = "f" * 40
ORIGINAL = "def greet():\n    return 'old'\n"
UPDATED = "def greet():\n    return 'hello'\n"


@pytest.fixture
def ready(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    monkeypatch.setenv("FORGE_PR_ALLOWED_REPOSITORY", "acme/app")
    plan = workflow_store.save_workflow(
        repository_full_name="acme/app", issue_number=42, issue_title="Improve greeting",
        issue_url="https://github.com/acme/app/issues/42",
        content={
            "summary": "Improve greeting", "requirements": ["Greet the user"],
            "acceptance_criteria": [], "implementation_steps": ["Update greet"],
            "risks": [], "assumptions": [],
        },
        status="reviewed",
    )
    revisions = code_generation.CodeGenerationContent(files=[
        code_generation.FileRevision(path="src/app.py", content=UPDATED)
    ])
    _, diff = code_generation._make_diff({"src/app.py": ORIGINAL}, revisions)
    workflow_store.save_code_proposal(
        proposal_id="proposal-1", repository_full_name="acme/app", issue_number=42,
        file_paths=["src/app.py"], diff=diff, expected_plan_updated_at=plan["updated_at"],
        base_commit_sha=COMMIT, file_shas={"src/app.py": BLOB},
        generated_files=[{"path": "src/app.py", "base_sha": BLOB, "mode": "100644", "content": UPDATED}],
    )
    monkeypatch.setattr(pull_requests, "_access_allowed", lambda request: True)
    posted = []

    async def session(request):
        return github_app.InstallationSession(
            installation_id=77,
            access_token="installation-token",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            permissions={"contents": "write", "pull_requests": "write"},
        )

    async def github_get(path, params=None, token=None):
        assert token == "installation-token"
        if path == "/repos/acme/app":
            return {
                "name": "app", "full_name": "acme/app", "description": None,
                "html_url": "https://github.com/acme/app", "private": True,
                "default_branch": "main",
            }
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": COMMIT}}
        if path.endswith(f"/git/commits/{COMMIT}"):
            return {"tree": {"sha": TREE}}
        if path.endswith(f"/git/trees/{TREE}"):
            return {"truncated": False, "tree": [
                {"path": "src/app.py", "type": "blob", "mode": "100644", "sha": BLOB}
            ]}
        raise AssertionError(path)

    async def read(owner, repo, branch, path, token, expected_sha=None):
        assert (branch, path, expected_sha) == (COMMIT, "src/app.py", BLOB)
        return ORIGINAL

    async def github_post(path, json_body, token):
        assert token == "installation-token"
        posted.append((path, json_body))
        if path.endswith("/git/blobs"):
            assert base64.b64decode(json_body["content"]).decode() == UPDATED
            return {"sha": NEW_BLOB}
        if path.endswith("/git/trees"):
            assert json_body == {"base_tree": TREE, "tree": [
                {"path": "src/app.py", "mode": "100644", "type": "blob", "sha": NEW_BLOB}
            ]}
            return {"sha": NEW_TREE}
        if path.endswith("/git/commits"):
            assert json_body["parents"] == [COMMIT]
            assert json_body["tree"] == NEW_TREE
            return {"sha": NEW_COMMIT}
        if path.endswith("/git/refs"):
            assert json_body["ref"].startswith("refs/heads/forge/issue-42-")
            return {"ref": json_body["ref"], "object": {"sha": NEW_COMMIT}}
        if path.endswith("/pulls"):
            assert json_body["draft"] is True
            return {
                "number": 7, "html_url": "https://github.com/acme/app/pull/7",
                "draft": True, "state": "open", "head": {"ref": json_body["head"]},
                "base": {"ref": json_body["base"]},
            }
        raise AssertionError(path)

    monkeypatch.setattr(pull_requests, "get_installation_session", session)
    monkeypatch.setattr(pull_requests, "github_get", github_get)
    monkeypatch.setattr(pull_requests, "_read_source_file", read)
    monkeypatch.setattr(pull_requests, "github_post", github_post)
    return posted


def payload(**updates):
    return {"proposal_id": "proposal-1", "confirm_repository": "acme/app", "confirm_issue_number": 42, **updates}


def test_explicit_approval_creates_one_draft_pr(ready):
    client = TestClient(app)
    response = client.post(BASE, json=payload())
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "created"
    assert result["pull_request_url"] == "https://github.com/acme/app/pull/7"
    assert len(ready) == 5
    assert client.post(BASE, json=payload()).status_code == 409
    assert len(ready) == 5


def test_confirmation_local_unlock_and_allowlist_are_required(ready, monkeypatch):
    client = TestClient(app)
    assert client.post(BASE, json=payload(confirm_repository="wrong/repo")).status_code == 422
    monkeypatch.setattr(pull_requests, "_access_allowed", lambda request: False)
    assert client.post(BASE, json=payload()).status_code == 403
    monkeypatch.setattr(pull_requests, "_access_allowed", lambda request: True)
    monkeypatch.setenv("FORGE_PR_ALLOWED_REPOSITORY", "another/repo")
    assert client.post(BASE, json=payload()).status_code == 403
    monkeypatch.delenv("FORGE_PR_ALLOWED_REPOSITORY")
    assert client.post(BASE, json=payload()).status_code == 503
    assert ready == []


def test_stale_branch_is_rejected_before_writes(ready, monkeypatch):
    async def stale(owner, repo, branch, token):
        return "1" * 40

    monkeypatch.setattr(pull_requests, "_branch_head", stale)
    response = TestClient(app).post(BASE, json=payload())
    assert response.status_code == 409
    assert ready == []
    assert workflow_store.get_pull_request_attempt("proposal-1") is None


def test_saved_files_must_match_reviewed_diff(ready, monkeypatch):
    async def different(owner, repo, branch, path, token, expected_sha=None):
        return "different original\n"

    monkeypatch.setattr(pull_requests, "_read_source_file", different)
    response = TestClient(app).post(BASE, json=payload())
    assert response.status_code == 409
    assert ready == []


def test_ambiguous_pr_failure_is_not_retried(ready, monkeypatch):
    original = pull_requests.github_post

    async def fail_at_pr(path, json_body, token):
        if path.endswith("/pulls"):
            raise HTTPException(status_code=502, detail="Unable to reach the GitHub API.")
        return await original(path, json_body, token)

    monkeypatch.setattr(pull_requests, "github_post", fail_at_pr)
    client = TestClient(app)
    response = client.post(BASE, json=payload())
    assert response.status_code == 502
    attempt = workflow_store.get_pull_request_attempt("proposal-1")
    assert attempt["status"] == "uncertain"
    assert "Inspect" in attempt["message"]
    assert client.post(BASE, json=payload()).status_code == 409
    assert len(ready) == 4


@pytest.mark.parametrize(
    "permissions",
    [None, {"contents": "read", "pull_requests": "write"}, {"contents": "write", "pull_requests": "read"}],
)
def test_missing_write_permissions_prevent_writes(ready, monkeypatch, permissions):
    async def session(request):
        return github_app.InstallationSession(
            installation_id=77,
            access_token="installation-token",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            permissions=permissions,
        )

    monkeypatch.setattr(pull_requests, "get_installation_session", session)
    response = TestClient(app).post(BASE, json=payload())
    assert response.status_code == 403
    assert ready == []
    assert workflow_store.get_pull_request_attempt("proposal-1") is None


def test_older_proposal_requires_regeneration(ready, monkeypatch):
    original = pull_requests._current_proposal

    def older(*args):
        plan, proposal = original(*args)
        return plan, {**proposal, "has_pr_content": False}

    monkeypatch.setattr(pull_requests, "_current_proposal", older)
    response = TestClient(app).post(BASE, json=payload())
    assert response.status_code == 409
    assert "Regenerate" in response.json()["detail"]
    assert ready == []


@pytest.mark.parametrize("stage", ["branch", "pr"])
def test_malformed_write_response_is_uncertain_and_not_retried(ready, monkeypatch, stage):
    original = pull_requests.github_post

    async def malformed(path, json_body, token):
        if (stage == "branch" and path.endswith("/git/refs")) or (stage == "pr" and path.endswith("/pulls")):
            return {"unexpected": True}
        return await original(path, json_body, token)

    monkeypatch.setattr(pull_requests, "github_post", malformed)
    client = TestClient(app)
    assert client.post(BASE, json=payload()).status_code == 502
    attempt = workflow_store.get_pull_request_attempt("proposal-1")
    assert attempt["status"] == "uncertain"
    assert attempt["branch"].startswith("forge/issue-42-")
    posted_before_retry = len(ready)
    assert client.post(BASE, json=payload()).status_code == 409
    assert len(ready) == posted_before_retry


def test_plan_change_during_preparation_prevents_branch_creation(ready, monkeypatch):
    original = pull_requests._verify_current
    calls = 0

    def changed(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise HTTPException(status_code=409, detail="The plan changed.")
        return original(*args)

    monkeypatch.setattr(pull_requests, "_verify_current", changed)
    response = TestClient(app).post(BASE, json=payload())
    assert response.status_code == 409
    assert all(not path.endswith("/git/refs") for path, _ in ready)
    assert workflow_store.get_pull_request_attempt("proposal-1")["status"] == "failed"


def test_workflow_file_changes_are_rejected(ready, monkeypatch):
    path = ".github/workflows/ci.yml"
    current = pull_requests._current_proposal
    github = pull_requests.github_get

    def workflow_proposal(*args):
        plan, proposal = current(*args)
        return plan, {**proposal, "file_paths": [path], "file_shas": {path: BLOB}}

    async def workflow_tree(url, params=None, token=None):
        if url.endswith(f"/git/trees/{TREE}"):
            return {"truncated": False, "tree": [{"path": path, "type": "blob", "mode": "100644", "sha": BLOB}]}
        return await github(url, params=params, token=token)

    monkeypatch.setattr(pull_requests, "_current_proposal", workflow_proposal)
    monkeypatch.setattr(pull_requests, "get_proposal_files", lambda proposal_id: [
        {"path": path, "base_sha": BLOB, "mode": "100644", "content": UPDATED},
    ])
    monkeypatch.setattr(pull_requests, "github_get", workflow_tree)
    response = TestClient(app).post(BASE, json=payload())
    assert response.status_code == 409
    assert ready == []


def test_attempt_history_survives_plan_changes(ready, monkeypatch):
    async def allow_access(request, owner, repo):
        return None

    monkeypatch.setattr(pull_requests, "_repository_access", allow_access)
    client = TestClient(app)
    assert client.post(BASE, json=payload()).status_code == 200
    plan = workflow_store.get_workflow("acme/app", 42)
    workflow_store.save_workflow(
        repository_full_name="acme/app", issue_number=42,
        issue_title=plan["issue_title"], issue_url=plan["issue_url"],
        content=plan, status="draft",
    )
    response = client.get(f"{BASE}/attempts")
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["status"] == "created"
    assert response.json()[0]["branch"].startswith("forge/issue-42-")


def test_draft_pr_can_add_a_new_reviewed_file(ready, monkeypatch):
    plan = workflow_store.get_workflow("acme/app", 42)
    content = "def test_example():\n    assert True\n"
    revisions = code_generation.CodeGenerationContent(files=[
        code_generation.FileRevision(path="test_app.py", content=content),
    ])
    _, diff = code_generation._make_diff({"test_app.py": None}, revisions)
    workflow_store.save_code_proposal(
        proposal_id="proposal-new", repository_full_name="acme/app", issue_number=42,
        file_paths=["test_app.py"], diff=diff, expected_plan_updated_at=plan["updated_at"],
        base_commit_sha=COMMIT, file_shas={"test_app.py": ""},
        generated_files=[{"path": "test_app.py", "base_sha": "", "mode": "100644", "content": content}],
    )
    posted = []

    async def github_post(path, json_body, token):
        posted.append((path, json_body))
        if path.endswith("/git/blobs"):
            assert base64.b64decode(json_body["content"]).decode() == content
            return {"sha": NEW_BLOB}
        if path.endswith("/git/trees"):
            assert json_body["tree"] == [{"path": "test_app.py", "mode": "100644", "type": "blob", "sha": NEW_BLOB}]
            return {"sha": NEW_TREE}
        if path.endswith("/git/commits"):
            return {"sha": NEW_COMMIT}
        if path.endswith("/git/refs"):
            return {"ref": json_body["ref"], "object": {"sha": NEW_COMMIT}}
        if path.endswith("/pulls"):
            return {
                "number": 7, "html_url": "https://github.com/acme/app/pull/7",
                "draft": True, "state": "open", "head": {"ref": json_body["head"]},
                "base": {"ref": json_body["base"]},
            }
        raise AssertionError(path)

    monkeypatch.setattr(pull_requests, "github_post", github_post)
    response = TestClient(app).post(BASE, json=payload(proposal_id="proposal-new"))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "created"
    assert len(posted) == 5


def test_draft_pr_rejects_new_file_already_in_base(ready, monkeypatch):
    plan = workflow_store.get_workflow("acme/app", 42)
    content = "new content\n"
    _, diff = code_generation._make_diff(
        {"src/app.py": None},
        code_generation.CodeGenerationContent(files=[code_generation.FileRevision(path="src/app.py", content=content)]),
    )
    workflow_store.save_code_proposal(
        proposal_id="proposal-new", repository_full_name="acme/app", issue_number=42,
        file_paths=["src/app.py"], diff=diff, expected_plan_updated_at=plan["updated_at"],
        base_commit_sha=COMMIT, file_shas={"src/app.py": ""},
        generated_files=[{"path": "src/app.py", "base_sha": "", "mode": "100644", "content": content}],
    )
    response = TestClient(app).post(BASE, json=payload(proposal_id="proposal-new"))
    assert response.status_code == 409
    assert ready == []
