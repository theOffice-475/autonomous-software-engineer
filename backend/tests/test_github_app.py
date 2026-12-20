import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import github_app, routes
from app import workflow_store
from app.main import app


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def clear_installation_state():
    github_app.pending_install_states.clear()
    github_app.installation_sessions.clear()
    yield
    github_app.pending_install_states.clear()
    github_app.installation_sessions.clear()


def configure_app(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_APP_ID", "12345")
    monkeypatch.setenv("GITHUB_APP_SLUG", "forge-test")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "not-used-in-this-test")


def test_installation_requires_a_valid_state_and_creates_session(
    monkeypatch, client
) -> None:
    configure_app(monkeypatch)

    async def fake_create_token(installation_id):
        assert installation_id == 77
        return github_app.InstallationTokenResponse(
            token="installation-token",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            permissions={"contents": "write", "pull_requests": "write"},
        )

    monkeypatch.setattr(
        github_app, "_create_installation_token", fake_create_token
    )

    install_response = client.get("/api/github/install")
    state = client.cookies.get(github_app.STATE_COOKIE)
    installation_url = install_response.json()["installation_url"]

    assert install_response.status_code == 200
    assert "https://github.com/apps/forge-test/installations/new" in installation_url
    assert state and state in installation_url

    callback_response = client.get(
        "/api/github/setup",
        params={
            "state": state,
            "setup_action": "install",
            "installation_id": 77,
        },
        follow_redirects=False,
    )

    assert callback_response.status_code == 303
    assert callback_response.headers["location"].endswith("/?github=connected")
    assert client.cookies.get(github_app.SESSION_COOKIE)
    session = github_app.installation_sessions[client.cookies.get(github_app.SESSION_COOKIE)]
    assert session.permissions == {"contents": "write", "pull_requests": "write"}


def test_restored_installation_refreshes_token_permissions(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflows.sqlite3"))
    session_id = "persisted-session"
    workflow_store.save_installation_session(
        session_id, 77, datetime.now(timezone.utc) + timedelta(days=1)
    )
    tokens = iter([
        github_app.InstallationTokenResponse(
            token="first-token",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            permissions={"contents": "write", "pull_requests": "write"},
        ),
        github_app.InstallationTokenResponse(
            token="refreshed-token",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            permissions={"contents": "read", "pull_requests": "write"},
        ),
    ])

    async def create_token(installation_id):
        assert installation_id == 77
        return next(tokens)

    monkeypatch.setattr(github_app, "_create_installation_token", create_token)
    request = Request({
        "type": "http",
        "headers": [(b"cookie", f"{github_app.SESSION_COOKIE}={session_id}".encode())],
    })

    session = asyncio.run(github_app.get_installation_session(request))
    assert session is not None
    assert session.access_token == "first-token"
    assert session.permissions == {"contents": "write", "pull_requests": "write"}
    session.expires_at = datetime.now(timezone.utc)
    session = asyncio.run(github_app.get_installation_session(request))
    assert session is not None
    assert session.access_token == "refreshed-token"
    assert session.permissions == {"contents": "read", "pull_requests": "write"}


def test_installed_repository_list_uses_the_installation_token(
    monkeypatch, client
) -> None:
    configure_app(monkeypatch)
    session_id = "test-session"
    github_app.installation_sessions[session_id] = github_app.InstallationSession(
        installation_id=77,
        access_token="installation-token",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    client.cookies.set(github_app.SESSION_COOKIE, session_id)

    async def fake_github_get(path, params=None, token=None):
        assert path == "/installation/repositories"
        assert params == {"page": 2, "per_page": 100}
        assert token == "installation-token"
        return {
            "repositories": [
                {
                    "id": 5,
                    "name": "private",
                    "full_name": "acme/private",
                    "description": None,
                    "html_url": "https://github.com/acme/private",
                    "private": True,
                    "default_branch": "main",
                }
            ]
        }

    monkeypatch.setattr(github_app, "github_get", fake_github_get)

    response = client.get("/api/github/repositories?page=2")

    assert response.status_code == 200
    assert response.json()[0]["full_name"] == "acme/private"
    assert response.json()[0]["private"] is True


def test_existing_installation_can_be_completed_from_pending_browser(
    monkeypatch, client
) -> None:
    configure_app(monkeypatch)

    async def fake_create_token(installation_id):
        assert installation_id == 77
        return github_app.InstallationTokenResponse(
            token="installation-token",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )

    monkeypatch.setattr(
        github_app, "_create_installation_token", fake_create_token
    )
    client.get("/api/github/install")

    response = client.post(
        "/api/github/complete",
        json={"installation_id": 77},
    )

    assert response.status_code == 200
    assert response.json() == {"connected": True}
    assert client.cookies.get(github_app.SESSION_COOKIE)
    assert client.get("/api/github/status").json() == {
        "configured": True,
        "connected": True,
        "pending_install": False,
    }


def test_installed_session_authorizes_private_repository_lookup(
    monkeypatch, client
) -> None:
    session_id = "test-session"
    github_app.installation_sessions[session_id] = github_app.InstallationSession(
        installation_id=77,
        access_token="installation-token",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    client.cookies.set(github_app.SESSION_COOKIE, session_id)

    async def fake_github_get(path, params=None, token=None):
        assert path == "/repos/acme/private"
        assert token == "installation-token"
        return {
            "name": "private",
            "full_name": "acme/private",
            "description": None,
            "html_url": "https://github.com/acme/private",
            "private": True,
            "default_branch": "main",
        }

    monkeypatch.setattr(routes, "github_get", fake_github_get)

    response = client.get("/api/repositories/acme/private")

    assert response.status_code == 200
    assert response.json()["private"] is True


def test_repository_list_requires_an_installation(client) -> None:
    response = client.get("/api/github/repositories")

    assert response.status_code == 401


def test_persisted_installation_session_is_restored_after_restart(
    monkeypatch, client, tmp_path
) -> None:
    configure_app(monkeypatch)
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflows.sqlite3"))
    session_id = "persisted-session"
    workflow_store.save_installation_session(
        session_id,
        77,
        datetime.now(timezone.utc) + timedelta(days=1),
    )
    client.cookies.set(github_app.SESSION_COOKIE, session_id)

    async def fake_create_token(installation_id):
        assert installation_id == 77
        return github_app.InstallationTokenResponse(
            token="refreshed-installation-token",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )

    async def fake_github_get(path, params=None, token=None):
        assert path == "/installation/repositories"
        assert token == "refreshed-installation-token"
        return {"repositories": []}

    monkeypatch.setattr(
        github_app, "_create_installation_token", fake_create_token
    )
    monkeypatch.setattr(github_app, "github_get", fake_github_get)

    status_response = client.get("/api/github/status")
    repositories_response = client.get("/api/github/repositories")

    assert status_response.json()["connected"] is True
    assert repositories_response.status_code == 200
    assert repositories_response.json() == []


def test_installation_callback_rejects_unbound_state(
    monkeypatch, client
) -> None:
    configure_app(monkeypatch)

    response = client.get(
        "/api/github/setup",
        params={
            "state": "a" * 43,
            "setup_action": "install",
            "installation_id": 77,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/?github=retry")


def test_installation_callback_returns_retry_when_state_expired(
    monkeypatch, client
) -> None:
    configure_app(monkeypatch)
    state = "a" * 43
    github_app.pending_install_states[state] = time.time() - 1
    client.cookies.set(github_app.STATE_COOKIE, state)

    response = client.get(
        "/api/github/setup",
        params={
            "state": state,
            "setup_action": "install",
            "installation_id": 77,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/?github=expired")
