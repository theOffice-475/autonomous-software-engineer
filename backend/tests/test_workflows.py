from fastapi.testclient import TestClient

from app import workflows
from app.analysis_agent import AnalysisContent
from app.main import app

client = TestClient(app)


def issue_payload():
    return {
        "number": 12,
        "title": "Support file operations",
        "body": "Document how files should be handled.",
        "state": "open",
        "html_url": "https://github.com/owner/repo/issues/12",
        "created_at": "2025-01-01T10:00:00Z",
        "user": {"login": "contributor"},
        "labels": [{"name": "documentation", "color": "aabbcc"}],
    }


def install_github_issue_stub(monkeypatch):
    async def fake_token(request):
        return None

    async def fake_github_get(path, params=None, token=None):
        assert path == "/repos/owner/repo/issues/12"
        assert token is None
        return issue_payload()

    monkeypatch.setattr(workflows, "get_installation_access_token", fake_token)
    monkeypatch.setattr(workflows, "github_get", fake_github_get)


def test_issue_analysis_is_saved_and_loaded_from_workflow_database(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflows.sqlite3"))
    install_github_issue_stub(monkeypatch)

    async def fake_analyze_issue(**kwargs):
        assert kwargs["repository_full_name"] == "owner/repo"
        assert kwargs["issue_number"] == 12
        assert kwargs["title"] == "Support file operations"
        assert kwargs["body"] == "Document how files should be handled."
        assert kwargs["labels"] == ["documentation"]
        return AnalysisContent(
            summary="Document file behavior",
            requirements=["Describe file handling"],
            acceptance_criteria=["The docs explain file operations"],
            implementation_steps=["Update the documentation"],
            risks=[],
            assumptions=[],
        )

    monkeypatch.setattr(workflows, "analyze_issue", fake_analyze_issue)

    response = client.post(
        "/api/repositories/owner/repo/issues/12/analysis"
    )

    assert response.status_code == 200
    assert response.json()["status"] == "draft"
    assert response.json()["requirements"] == ["Describe file handling"]

    loaded_response = client.get(
        "/api/repositories/owner/repo/issues/12/analysis"
    )

    assert loaded_response.status_code == 200
    assert loaded_response.json()["summary"] == "Document file behavior"
    assert loaded_response.json()["issue_url"] == issue_payload()["html_url"]


def test_user_can_edit_and_mark_saved_plan_reviewed(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflows.sqlite3"))
    install_github_issue_stub(monkeypatch)
    payload = {
        "summary": "Clarify file handling",
        "requirements": ["Document file handling"],
        "acceptance_criteria": ["Docs include file examples"],
        "implementation_steps": ["Update the documentation", "Run documentation checks"],
        "risks": ["Examples could become outdated"],
        "assumptions": ["The current behavior is intentional"],
        "status": "reviewed",
    }

    response = client.put(
        "/api/repositories/owner/repo/issues/12/analysis",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "reviewed"
    assert response.json()["risks"] == ["Examples could become outdated"]

    loaded_response = client.get(
        "/api/repositories/owner/repo/issues/12/analysis"
    )

    assert loaded_response.json()["summary"] == "Clarify file handling"
    assert loaded_response.json()["status"] == "reviewed"


def test_issue_analysis_does_not_accept_pull_requests(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflows.sqlite3"))

    async def fake_token(request):
        return None

    async def fake_github_get(path, params=None, token=None):
        return {"number": 12, "pull_request": {"url": "https://api.github.com"}}

    monkeypatch.setattr(workflows, "get_installation_access_token", fake_token)
    monkeypatch.setattr(workflows, "github_get", fake_github_get)

    response = client.post(
        "/api/repositories/owner/repo/issues/12/analysis"
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "GitHub resource is not an issue."
