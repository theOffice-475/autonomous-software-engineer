import asyncio

import httpx
import pytest
from fastapi import HTTPException

from app import github_client


def install_transport(monkeypatch, handler) -> None:
    transport = httpx.MockTransport(handler)
    async_client = httpx.AsyncClient

    def create_client(*args, **kwargs):
        kwargs["transport"] = transport
        return async_client(*args, **kwargs)

    monkeypatch.setattr(github_client.httpx, "AsyncClient", create_client)


def test_github_client_follows_same_origin_redirect(monkeypatch) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                301,
                headers={"Location": "https://api.github.com/repositories/123"},
                request=request,
            )
        return httpx.Response(200, json={"full_name": "new/name"}, request=request)

    install_transport(monkeypatch, handler)

    result = asyncio.run(github_client.github_get("/repos/old/name"))

    assert result == {"full_name": "new/name"}
    assert len(requests) == 2
    assert requests[1].url.host == "api.github.com"


def test_github_client_rejects_external_redirect(monkeypatch) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            301,
            headers={"Location": "https://example.com/redirect"},
            request=request,
        )

    install_transport(monkeypatch, handler)

    with pytest.raises(HTTPException) as error:
        asyncio.run(github_client.github_get("/repos/owner/repo"))

    assert error.value.status_code == 502
    assert len(requests) == 1


def test_github_client_does_not_repeat_redirected_write(monkeypatch) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(307, headers={"Location": "https://api.github.com/new"}, request=request)

    install_transport(monkeypatch, handler)
    with pytest.raises(HTTPException) as error:
        asyncio.run(github_client.github_post("/repos/owner/repo/pulls", {"draft": True}, "test-token"))
    assert error.value.status_code == 502
    assert len(requests) == 1


def test_github_rate_limit_reports_reset_and_connection_hint(monkeypatch) -> None:
    def handler(request):
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1704067200"},
            request=request,
        )

    install_transport(monkeypatch, handler)
    with pytest.raises(HTTPException) as error:
        asyncio.run(github_client.github_get("/repos/owner/repo"))
    assert error.value.status_code == 429
    assert "2024-01-01 00:00:00 UTC" in error.value.detail
    assert "Connect GitHub" in error.value.detail


@pytest.mark.parametrize("status", [403, 429])
def test_github_secondary_rate_limit_uses_retry_after(monkeypatch, status) -> None:
    def handler(request):
        return httpx.Response(status, headers={"Retry-After": "30"}, request=request)

    install_transport(monkeypatch, handler)
    with pytest.raises(HTTPException) as error:
        asyncio.run(github_client.github_get("/repos/owner/repo", token="test-token"))
    assert error.value.status_code == 429
    assert "30 seconds" in error.value.detail
    assert "Connect GitHub" not in error.value.detail
