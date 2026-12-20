from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import HTTPException

GITHUB_API_URL = "https://api.github.com"


async def github_request(
    method: str,
    path: str,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    token: Optional[str] = None,
) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "autonomous-software-engineer",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        async with httpx.AsyncClient(
            base_url=GITHUB_API_URL,
            headers=headers,
            timeout=10.0,
            follow_redirects=False,
        ) as client:
            response = await client.request(
                method, path, params=params, json=json_body
            )
            for _ in range(3):
                if not response.is_redirect:
                    break
                if method != "GET":
                    raise HTTPException(
                        status_code=502,
                        detail="GitHub redirected a write request; inspect GitHub before retrying.",
                    )

                location = response.headers.get("Location")
                if not location:
                    raise HTTPException(
                        status_code=502,
                        detail="GitHub returned a redirect without a location.",
                    )

                try:
                    redirect_url = urljoin(str(response.url), location)
                    redirect = urlsplit(redirect_url)
                    redirect_port = redirect.port
                except ValueError as exc:
                    raise HTTPException(
                        status_code=502,
                        detail="GitHub returned an unsafe redirect.",
                    ) from exc
                if (
                    redirect.scheme != "https"
                    or redirect.hostname != "api.github.com"
                    or redirect_port not in (None, 443)
                    or redirect.username is not None
                    or redirect.password is not None
                ):
                    raise HTTPException(
                        status_code=502,
                        detail="GitHub returned an unsafe redirect.",
                    )
                response = await client.request(method, redirect_url)
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=502, detail="Unable to reach the GitHub API."
        ) from exc

    if response.is_redirect:
        raise HTTPException(
            status_code=502, detail="GitHub returned too many redirects."
        )
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="GitHub resource not found.")
    if response.status_code == 429 or (
        response.status_code == 403
        and (
            response.headers.get("X-RateLimit-Remaining") == "0"
            or "Retry-After" in response.headers
        )
    ):
        detail = "GitHub API rate limit reached."
        retry_after = response.headers.get("Retry-After", "")
        reset = response.headers.get("X-RateLimit-Reset", "")
        if retry_after.isdigit() and len(retry_after) <= 6:
            detail += f" Try again after {retry_after} seconds."
        elif reset.isdigit() and len(reset) <= 12:
            try:
                reset_time = datetime.fromtimestamp(int(reset), timezone.utc)
            except (OverflowError, OSError, ValueError):
                detail += " Try again later."
            else:
                detail += f" Resets at {reset_time:%Y-%m-%d %H:%M:%S} UTC."
        else:
            detail += " Try again later."
        if not token:
            detail += " Connect GitHub to use an authenticated rate limit."
        raise HTTPException(status_code=429, detail=detail)
    if response.status_code == 403:
        raise HTTPException(
            status_code=502, detail="GitHub denied the API request."
        )
    if response.is_error:
        raise HTTPException(
            status_code=502, detail="GitHub API request failed."
        )

    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=502, detail="GitHub returned an invalid response."
        ) from exc


async def github_get(
    path: str,
    params: Optional[Dict[str, Any]] = None,
    token: Optional[str] = None,
) -> Any:
    return await github_request("GET", path, params=params, token=token)


async def github_post(
    path: str,
    json_body: Dict[str, Any],
    token: str,
) -> Any:
    return await github_request(
        "POST", path, json_body=json_body, token=token
    )
