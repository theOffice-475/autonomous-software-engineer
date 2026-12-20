from fastapi.testclient import TestClient

from app.main import app
from app import routes

client = TestClient(app)


def test_health_check() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ai_status_reports_configuration_without_exposing_credentials(monkeypatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sensitive-test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_BASE_URL", "https://api.openai.com/v1")
    response = client.get("/api/ai/status")
    assert response.status_code == 200
    assert response.json()["configured"] is True
    assert "not been verified" in response.json()["message"]
    assert "sensitive-test-key" not in response.text


def test_ai_status_reports_missing_and_invalid_configuration(monkeypatch) -> None:
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("LLM_MODEL", "test-model")
    assert client.get("/api/ai/status").json()["configured"] is False
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_API_BASE_URL", "http://example.test/v1")
    response = client.get("/api/ai/status")
    assert response.json()["configured"] is False
    assert "HTTPS" in response.json()["message"]


def test_get_repository(monkeypatch) -> None:
    async def fake_github_get(path, params=None):
        assert path == "/repos/fastapi/fastapi"
        assert params is None
        return {
            "name": "fastapi",
            "full_name": "fastapi/fastapi",
            "description": "A web framework",
            "html_url": "https://github.com/fastapi/fastapi",
            "private": False,
            "default_branch": "master",
        }

    monkeypatch.setattr(routes, "github_get", fake_github_get)

    response = client.get("/api/repositories/fastapi/fastapi")

    assert response.status_code == 200
    assert response.json()["full_name"] == "fastapi/fastapi"
    assert response.json()["private"] is False


def test_repository_reports_unexpected_github_response(monkeypatch) -> None:
    async def fake_github_get(path, params=None):
        return {"message": "Moved Permanently"}

    monkeypatch.setattr(routes, "github_get", fake_github_get)

    response = client.get("/api/repositories/fastapi/fastapi")

    assert response.status_code == 502
    assert response.json()["detail"] == "GitHub returned an unexpected response."


def test_get_issues_excludes_pull_requests_and_forwards_filters(
    monkeypatch,
) -> None:
    async def fake_github_get(path, params=None):
        assert path == "/repos/fastapi/fastapi/issues"
        assert params == {"state": "closed", "page": 2, "per_page": 100}
        return [
            {
                "number": 7,
                "title": "A real issue",
                "body": None,
                "state": "closed",
                "html_url": "https://github.com/fastapi/fastapi/issues/7",
                "created_at": "2025-01-01T10:00:00Z",
                "user": {"login": "contributor"},
                "labels": [],
            },
            {
                "number": 8,
                "title": "A pull request",
                "pull_request": {
                    "url": "https://api.github.com/repos/fastapi/fastapi/pulls/8"
                },
            },
        ]

    monkeypatch.setattr(routes, "github_get", fake_github_get)

    response = client.get(
        "/api/repositories/fastapi/fastapi/issues",
        params={"state": "closed", "page": 2, "per_page": 10},
    )

    assert response.status_code == 200
    assert [issue["number"] for issue in response.json()] == [7]


def test_issue_query_rejects_out_of_range_page_size() -> None:
    response = client.get(
        "/api/repositories/fastapi/fastapi/issues",
        params={"per_page": 101},
    )

    assert response.status_code == 422
