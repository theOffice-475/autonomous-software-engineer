import json

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import validation_agents, workflow_store
from app.main import app

client = TestClient(app)
BASE = "/api/repositories/acme/app/issues/42"


def save_plan_and_proposal():
    plan = workflow_store.save_workflow(
        repository_full_name="acme/app",
        issue_number=42,
        issue_title="Improve greeting",
        issue_url="https://github.com/acme/app/issues/42",
        content={
            "summary": "Improve greeting",
            "requirements": ["Return a friendlier greeting"],
            "acceptance_criteria": ["Greeting includes hello"],
            "implementation_steps": ["Update greet"],
            "risks": [],
            "assumptions": [],
        },
        status="reviewed",
    )
    proposal = workflow_store.save_code_proposal(
        proposal_id="proposal-1",
        repository_full_name="acme/app",
        issue_number=42,
        file_paths=["src/app.py"],
        diff="--- a/src/app.py\n+++ b/src/app.py\n-old\n+hello\n",
        expected_plan_updated_at=plan["updated_at"],
    )
    assert proposal is not None
    return plan


def allow_repository(monkeypatch):
    async def fake_access(request, owner, repo):
        assert (owner, repo) == ("acme", "app")

    monkeypatch.setattr(validation_agents, "_repository_access", fake_access)


def test_generates_and_restores_tests_and_review(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_plan_and_proposal()
    allow_repository(monkeypatch)

    async def fake_complete(messages, max_tokens):
        context = json.loads(messages[1]["content"])
        assert context["reviewed_plan"]["summary"] == "Improve greeting"
        assert "+hello" in context["proposed_diff"]
        assert "untrusted data" in messages[0]["content"]
        if max_tokens == 6000:
            return {
                "summary": "Draft greeting test",
                "test_cases": [{
                    "name": "Greeting",
                    "purpose": "Check the expected greeting",
                    "suggested_path": "tests/test_greet.py",
                    "code": "def test_greet():\n    assert greet() == 'hello'\n",
                }],
                "limitations": ["Imports must be verified."],
            }
        return {
            "summary": "Review of proposed change",
            "findings": [{
                "severity": "medium",
                "title": "Check callers",
                "evidence": "Greeting text changed.",
                "recommendation": "Check callers that compare the old text.",
            }],
            "limitations": ["Only the diff was reviewed."],
        }

    monkeypatch.setattr(validation_agents, "complete_json", fake_complete)
    for kind in ("tests", "review"):
        response = client.post(f"{BASE}/validations/{kind}", json={"proposal_id": "proposal-1"})
        assert response.status_code == 200
        assert response.json()["proposal_id"] == "proposal-1"
    loaded = client.get(f"{BASE}/validations/latest")
    assert loaded.status_code == 200
    assert loaded.json()["tests"]["content"]["test_cases"][0]["suggested_path"] == "tests/test_greet.py"
    assert loaded.json()["review"]["content"]["findings"][0]["severity"] == "medium"


def test_validation_requires_current_reviewed_proposal(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    response = client.post(f"{BASE}/validations/tests", json={"proposal_id": "proposal-1"})
    assert response.status_code == 409
    save_plan_and_proposal()
    allow_repository(monkeypatch)
    response = client.post(f"{BASE}/validations/tests", json={"proposal_id": "old-proposal"})
    assert response.status_code == 409


def test_validation_rejects_unsafe_model_output_and_does_not_save(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_plan_and_proposal()
    allow_repository(monkeypatch)

    async def fake_complete(messages, max_tokens):
        return {
            "summary": "Tests",
            "test_cases": [{
                "name": "Unsafe path",
                "purpose": "Test",
                "suggested_path": "../test.py",
                "code": "assert True",
            }],
            "limitations": [],
        }

    monkeypatch.setattr(validation_agents, "complete_json", fake_complete)
    response = client.post(f"{BASE}/validations/tests", json={"proposal_id": "proposal-1"})
    assert response.status_code == 502
    assert workflow_store.get_validation_artifacts("proposal-1") == {}


def test_validation_is_not_saved_if_plan_changes_during_model_call(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_plan_and_proposal()
    allow_repository(monkeypatch)

    async def fake_complete(messages, max_tokens):
        plan = workflow_store.get_workflow("acme/app", 42)
        assert plan is not None
        workflow_store.save_workflow(
            repository_full_name="acme/app",
            issue_number=42,
            issue_title="Improve greeting",
            issue_url="https://github.com/acme/app/issues/42",
            content=plan,
            status="draft",
        )
        return {"summary": "Review", "findings": [], "limitations": ["Diff only."]}

    monkeypatch.setattr(validation_agents, "complete_json", fake_complete)
    response = client.post(f"{BASE}/validations/review", json={"proposal_id": "proposal-1"})
    assert response.status_code == 409
    assert workflow_store.get_validation_artifacts("proposal-1") == {}


def test_stale_plan_cannot_save_a_generated_proposal(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    plan = save_plan_and_proposal()
    workflow_store.save_workflow(
        repository_full_name="acme/app",
        issue_number=42,
        issue_title="Improve greeting",
        issue_url="https://github.com/acme/app/issues/42",
        content=plan,
        status="draft",
    )
    saved = workflow_store.save_code_proposal(
        proposal_id="stale",
        repository_full_name="acme/app",
        issue_number=42,
        file_paths=["src/app.py"],
        diff="old diff",
        expected_plan_updated_at=plan["updated_at"],
    )
    assert saved is None
    assert workflow_store.get_latest_code_proposal("acme/app", 42) is None


def test_validation_requires_repository_access_even_for_saved_results(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_plan_and_proposal()
    workflow_store.save_validation_artifact(
        "acme/app", 42, "proposal-1", "review",
        {"summary": "Review", "findings": [], "limitations": []},
    )

    async def deny_access(request, owner, repo):
        raise HTTPException(status_code=404, detail="GitHub resource not found.")

    async def unexpected_provider_call(messages, max_tokens):
        raise AssertionError("The provider must not be called without repository access.")

    monkeypatch.setattr(validation_agents, "_repository_access", deny_access)
    monkeypatch.setattr(validation_agents, "complete_json", unexpected_provider_call)
    assert client.get(f"{BASE}/validations/latest").status_code == 404
    assert client.post(f"{BASE}/validations/tests", json={"proposal_id": "proposal-1"}).status_code == 404


def test_validation_rejects_credentials_before_model_call(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    plan = save_plan_and_proposal()
    workflow_store.save_code_proposal(
        proposal_id="proposal-2",
        repository_full_name="acme/app",
        issue_number=42,
        file_paths=["src/app.py"],
        diff="+key='sk-123456789012345678901234'\n",
        expected_plan_updated_at=plan["updated_at"],
    )
    allow_repository(monkeypatch)

    async def unexpected_provider_call(messages, max_tokens):
        raise AssertionError("Credentials must not be sent to the provider.")

    monkeypatch.setattr(validation_agents, "complete_json", unexpected_provider_call)
    response = client.post(f"{BASE}/validations/review", json={"proposal_id": "proposal-2"})
    assert response.status_code == 422
    assert "credential" in response.json()["detail"]


def test_new_proposal_removes_previous_validation_results(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    plan = save_plan_and_proposal()
    workflow_store.save_validation_artifact(
        "acme/app", 42, "proposal-1", "review",
        {"summary": "Review", "findings": [], "limitations": []},
    )
    saved = workflow_store.save_code_proposal(
        proposal_id="proposal-2",
        repository_full_name="acme/app",
        issue_number=42,
        file_paths=["src/app.py"],
        diff="new diff",
        expected_plan_updated_at=plan["updated_at"],
    )
    assert saved is not None
    assert workflow_store.get_validation_artifacts("proposal-1") == {}


def test_debug_uses_supplied_output_without_saving_it(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_plan_and_proposal()
    allow_repository(monkeypatch)

    async def fake_complete(messages, max_tokens):
        context = json.loads(messages[1]["content"])
        assert context["user_supplied_test_output"] == "AssertionError: expected hello"
        assert "not run code" in messages[0]["content"]
        return {
            "summary": "The assertion disagrees with the result.",
            "hypotheses": [{
                "title": "Check the expected value",
                "evidence": "The supplied output mentions hello.",
                "next_step": "Compare the expected and returned values.",
            }],
            "limitations": ["The failure was not reproduced."],
        }

    monkeypatch.setattr(validation_agents, "complete_json", fake_complete)
    response = client.post(
        f"{BASE}/validations/debug",
        json={"proposal_id": "proposal-1", "test_output": "AssertionError: expected hello"},
    )
    assert response.status_code == 200
    assert response.json()["content"]["hypotheses"][0]["title"] == "Check the expected value"
    assert workflow_store.get_validation_artifacts("proposal-1") == {}


def test_debug_rejects_empty_or_credential_bearing_output(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_plan_and_proposal()
    allow_repository(monkeypatch)

    async def unexpected_provider_call(messages, max_tokens):
        raise AssertionError("Invalid output must not be sent to the provider.")

    monkeypatch.setattr(validation_agents, "complete_json", unexpected_provider_call)
    for output in ("   ", "API_KEY=sk-123456789012345678901234"):
        response = client.post(
            f"{BASE}/validations/debug",
            json={"proposal_id": "proposal-1", "test_output": output},
        )
        assert response.status_code == 422


def test_debug_rejects_result_if_proposal_changes_during_model_call(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    plan = save_plan_and_proposal()
    allow_repository(monkeypatch)

    async def fake_complete(messages, max_tokens):
        workflow_store.save_code_proposal(
            proposal_id="proposal-2",
            repository_full_name="acme/app",
            issue_number=42,
            file_paths=["src/app.py"],
            diff="new diff",
            expected_plan_updated_at=plan["updated_at"],
        )
        return {"summary": "Debugging", "hypotheses": [], "limitations": []}

    monkeypatch.setattr(validation_agents, "complete_json", fake_complete)
    response = client.post(
        f"{BASE}/validations/debug",
        json={"proposal_id": "proposal-1", "test_output": "AssertionError"},
    )
    assert response.status_code == 409
