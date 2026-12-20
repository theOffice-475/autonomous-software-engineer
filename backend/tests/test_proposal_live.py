import json
import os

import pytest
from fastapi.testclient import TestClient

from app import code_generation, workflow_store
from app.main import app


@pytest.mark.skipif(os.getenv("FORGE_GITHUB_LIVE") != "1", reason="Requires public GitHub access")
def test_proposal_pins_real_repository_content_with_mocked_model(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    workflow_store.save_workflow(
        repository_full_name="octocat/Spoon-Knife",
        issue_number=1,
        issue_title="Synthetic test",
        issue_url="https://github.com/octocat/Spoon-Knife/issues/1",
        content={
            "summary": "Test snapshot pinning",
            "requirements": ["Add a comment"],
            "acceptance_criteria": [],
            "implementation_steps": ["Add the comment"],
            "risks": [],
            "assumptions": [],
        },
        status="reviewed",
    )

    async def fake_model(messages, max_tokens):
        context = json.loads(messages[1]["content"])
        original = context["selected_source_files"][0]
        return {"files": [{"path": original["path"], "content": original["content"] + "\n<!-- test -->\n"}]}

    monkeypatch.setattr(code_generation, "complete_json", fake_model)
    with TestClient(app) as client:
        response = client.post(
            "/api/repositories/octocat/Spoon-Knife/issues/1/proposals",
            json={"file_paths": ["index.html"]},
        )
    assert response.status_code == 200, response.text
    proposal = response.json()
    assert len(proposal["base_commit_sha"]) == 40
    saved = workflow_store.get_latest_code_proposal("octocat/Spoon-Knife", 1)
    assert saved is not None
    assert len(saved["file_shas"]["index.html"]) == 40


@pytest.mark.skipif(os.getenv("FORGE_GITHUB_LIVE") != "1", reason="Requires public GitHub access")
def test_new_file_absence_is_verified_on_real_commit(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    workflow_store.save_workflow(
        repository_full_name="octocat/Spoon-Knife", issue_number=1,
        issue_title="Synthetic test", issue_url="https://github.com/octocat/Spoon-Knife/issues/1",
        content={
            "summary": "Test a new file", "requirements": [], "acceptance_criteria": [],
            "implementation_steps": [], "risks": [], "assumptions": [],
        }, status="reviewed",
    )

    async def fake_model(messages, max_tokens):
        return {"files": [{"path": "forge_synthetic_test_file.py", "content": "def test_example():\n    assert True\n"}]}

    monkeypatch.setattr(code_generation, "complete_json", fake_model)
    with TestClient(app) as client:
        response = client.post(
            "/api/repositories/octocat/Spoon-Knife/issues/1/proposals",
            json={"file_paths": ["index.html"], "new_file_paths": ["forge_synthetic_test_file.py"]},
        )
    assert response.status_code == 200, response.text
    assert response.json()["diff"].startswith("--- /dev/null\n+++ b/forge_synthetic_test_file.py\n")
