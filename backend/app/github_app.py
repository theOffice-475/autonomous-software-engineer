import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

import jwt
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, ValidationError
from starlette.responses import RedirectResponse

from app.github_client import github_get, github_post
from app.workflow_store import get_installation_id, save_installation_session

router = APIRouter(prefix="/api/github", tags=["github-app"])
STATE_COOKIE = "forge_install_state"
SESSION_COOKIE = "forge_github_session"
STATE_TTL_SECONDS = 30 * 60
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60
pending_install_states: Dict[str, float] = {}
installation_sessions: Dict[str, "InstallationSession"] = {}


class InstallationTokenResponse(BaseModel):
    token: str
    expires_at: datetime
    permissions: Optional[Dict[str, str]] = None


class InstalledRepository(BaseModel):
    id: int
    name: str
    full_name: str
    description: Optional[str] = None
    html_url: str
    private: bool
    default_branch: str


class InstallationCompletionRequest(BaseModel):
    installation_id: int = Field(gt=0)


@dataclass
class InstallationSession:
    installation_id: int
    access_token: str
    expires_at: datetime
    permissions: Optional[Dict[str, str]] = None


def _app_settings() -> Tuple[str, str, str]:
    app_id = os.getenv("GITHUB_APP_ID", "").strip()
    app_slug = os.getenv("GITHUB_APP_SLUG", "").strip()
    private_key = os.getenv("GITHUB_APP_PRIVATE_KEY", "").replace(
        "\\n", "\n"
    )
    if not app_id or not app_slug or not private_key:
        raise HTTPException(
            status_code=503,
            detail=(
                "GitHub App is not configured. Set GITHUB_APP_ID, "
                "GITHUB_APP_SLUG, and GITHUB_APP_PRIVATE_KEY."
            ),
        )
    return app_id, app_slug, private_key


def _cookie_is_secure() -> bool:
    return os.getenv("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")


def _create_app_jwt() -> str:
    app_id, _, private_key = _app_settings()
    issued_at = int(time.time())
    try:
        return jwt.encode(
            {
                "iat": issued_at - 60,
                "exp": issued_at + 9 * 60,
                "iss": app_id,
            },
            private_key,
            algorithm="RS256",
        )
    except (jwt.PyJWTError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="The configured GitHub App private key is invalid.",
        ) from exc


async def _create_installation_token(
    installation_id: int,
) -> InstallationTokenResponse:
    result = await github_post(
        f"/app/installations/{installation_id}/access_tokens",
        json_body={},
        token=_create_app_jwt(),
    )
    try:
        return InstallationTokenResponse.model_validate(result)
    except ValidationError as exc:
        raise HTTPException(
            status_code=502,
            detail="GitHub returned an invalid installation token response.",
        ) from exc


async def get_installation_session(request: Request) -> Optional[InstallationSession]:
    session_id = request.cookies.get(SESSION_COOKIE)
    session = installation_sessions.get(session_id or "")
    if session is None:
        installation_id = get_installation_id(session_id or "")
        if installation_id is None:
            return None
        token = await _create_installation_token(installation_id)
        session = InstallationSession(
            installation_id=installation_id,
            access_token=token.token,
            expires_at=token.expires_at,
            permissions=token.permissions,
        )
        installation_sessions[session_id or ""] = session

    if session.expires_at <= datetime.now(timezone.utc) + timedelta(seconds=30):
        token = await _create_installation_token(session.installation_id)
        session.access_token = token.token
        session.expires_at = token.expires_at
        session.permissions = token.permissions

    return session


async def get_installation_access_token(request: Request) -> Optional[str]:
    session = await get_installation_session(request)
    return session.access_token if session is not None else None


def _consume_pending_install_state(
    request: Request, expected_state: Optional[str] = None
) -> str:
    cookie_state = request.cookies.get(STATE_COOKIE)
    if (
        not cookie_state
        or (
            expected_state is not None
            and not secrets.compare_digest(expected_state, cookie_state)
        )
    ):
        return "retry"

    expires_at = pending_install_states.get(cookie_state)
    if expires_at is None:
        return "retry"
    if expires_at <= time.time():
        pending_install_states.pop(cookie_state, None)
        return "expired"

    pending_install_states.pop(cookie_state, None)
    return "valid"


def _save_installation_session(
    response: Response,
    installation_id: int,
    token: InstallationTokenResponse,
) -> None:
    session_id = secrets.token_urlsafe(32)
    session_expires_at = datetime.now(timezone.utc) + timedelta(
        seconds=SESSION_TTL_SECONDS
    )
    save_installation_session(
        session_id, installation_id, session_expires_at
    )
    installation_sessions[session_id] = InstallationSession(
        installation_id=installation_id,
        access_token=token.token,
        expires_at=token.expires_at,
        permissions=token.permissions,
    )
    response.set_cookie(
        SESSION_COOKIE,
        session_id,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=_cookie_is_secure(),
        samesite="lax",
        path="/",
    )


@router.get("/status")
async def github_app_status(request: Request) -> dict:
    configured = all(
        os.getenv(key, "").strip()
        for key in (
            "GITHUB_APP_ID",
            "GITHUB_APP_SLUG",
            "GITHUB_APP_PRIVATE_KEY",
        )
    )
    session_id = request.cookies.get(SESSION_COOKIE)
    state_cookie = request.cookies.get(STATE_COOKIE)
    state_expires_at = pending_install_states.get(state_cookie or "")
    connected = session_id in installation_sessions
    if not connected and session_id:
        connected = get_installation_id(session_id) is not None
    return {
        "configured": configured,
        "connected": connected,
        "pending_install": bool(
            state_expires_at and state_expires_at > time.time()
        ),
    }


@router.get("/install")
async def start_github_install(response: Response) -> dict:
    _, app_slug, _ = _app_settings()
    now = time.time()
    for existing_state, expires_at in list(pending_install_states.items()):
        if expires_at <= now:
            del pending_install_states[existing_state]

    state = secrets.token_urlsafe(32)
    pending_install_states[state] = now + STATE_TTL_SECONDS
    install_url = (
        f"https://github.com/apps/{quote(app_slug, safe='')}"
        f"/installations/new?{urlencode({'state': state})}"
    )
    response.set_cookie(
        STATE_COOKIE,
        state,
        max_age=STATE_TTL_SECONDS,
        httponly=True,
        secure=_cookie_is_secure(),
        samesite="lax",
        path="/api/github",
    )
    return {"installation_url": install_url}


@router.get("/setup")
async def finish_github_install(
    request: Request,
    state: str = Query(min_length=32, max_length=128),
    setup_action: str = Query(),
    installation_id: Optional[int] = Query(default=None, ge=1),
) -> RedirectResponse:
    _app_settings()
    state_result = _consume_pending_install_state(request, state)
    frontend_origin = os.getenv(
        "FRONTEND_ORIGIN", "http://localhost:5173"
    ).rstrip("/")
    if state_result != "valid":
        response = RedirectResponse(
            f"{frontend_origin}/?github={state_result}",
            status_code=303,
        )
        response.delete_cookie(STATE_COOKIE, path="/api/github")
        return response

    if setup_action != "install" or installation_id is None:
        response = RedirectResponse(
            f"{frontend_origin}/?github=cancelled", status_code=303
        )
        response.delete_cookie(STATE_COOKIE, path="/api/github")
        return response

    token = await _create_installation_token(installation_id)
    response = RedirectResponse(
        f"{frontend_origin}/?github=connected", status_code=303
    )
    _save_installation_session(response, installation_id, token)
    response.delete_cookie(STATE_COOKIE, path="/api/github")
    return response


@router.post("/complete")
async def complete_existing_installation(
    payload: InstallationCompletionRequest,
    request: Request,
    response: Response,
) -> dict:
    _app_settings()
    state_result = _consume_pending_install_state(request)
    if state_result != "valid":
        raise HTTPException(
            status_code=410 if state_result == "expired" else 400,
            detail=(
                "GitHub installation timed out. Start the connection again."
                if state_result == "expired"
                else "Start Connect GitHub again in this browser before completing the installation."
            ),
        )

    token = await _create_installation_token(payload.installation_id)
    _save_installation_session(response, payload.installation_id, token)
    response.delete_cookie(STATE_COOKIE, path="/api/github")
    return {"connected": True}


@router.get("/repositories", response_model=List[InstalledRepository])
async def list_installed_repositories(
    request: Request,
    page: int = Query(default=1, ge=1),
) -> List[InstalledRepository]:
    token = await get_installation_access_token(request)
    if token is None:
        raise HTTPException(
            status_code=401,
            detail="Connect a GitHub App installation to list repositories.",
        )

    result = await github_get(
        "/installation/repositories",
        params={"page": page, "per_page": 100},
        token=token,
    )
    repositories = result.get("repositories") if isinstance(result, dict) else None
    if not isinstance(repositories, list):
        raise HTTPException(
            status_code=502,
            detail="GitHub returned an unexpected repository list.",
        )
    try:
        return [
            InstalledRepository.model_validate(repository)
            for repository in repositories
        ]
    except ValidationError as exc:
        raise HTTPException(
            status_code=502,
            detail="GitHub returned an unexpected repository list.",
        ) from exc
