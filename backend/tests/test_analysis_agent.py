import asyncio
import json as json_module

import httpx
import pytest
from fastapi import HTTPException

from app import analysis_agent, llm_client


def test_analyze_issue_sends_structured_issue_text_to_configured_provider(
    monkeypatch,
) -> None:
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    result = {
        "summary": "Support file operations",
        "requirements": ["Document file handling"],
        "acceptance_criteria": ["A files section is present"],
        "implementation_steps": ["Update the documentation"],
        "risks": [],
        "assumptions": [],
    }

    class FakeResponse:
        status_code = 200
        is_success = True

        def json(self):
            return {"choices": [{"message": {"content": json_module.dumps(result)}}]}

    class FakeClient:
        def __init__(self, **kwargs):
            assert kwargs == {
                "timeout": httpx.Timeout(180.0, connect=10.0),
                "follow_redirects": False,
            }

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, headers, json):
            assert url == "https://api.openai.com/v1/chat/completions"
            assert headers["Authorization"] == "Bearer test-key"
            assert json["model"] == "test-model"
            assert json["response_format"] == {"type": "json_object"}
            issue_data = json_module.loads(json["messages"][1]["content"])
            assert issue_data["repository"] == "owner/repo"
            assert issue_data["title"] == "Support files"
            assert issue_data["body"] == "Document file handling."
            return FakeResponse()

    monkeypatch.setattr(llm_client.httpx, "AsyncClient", FakeClient)

    analysis = asyncio.run(
        analysis_agent.analyze_issue(
            "owner/repo", 12, "Support files", "Document file handling.", ["docs"]
        )
    )

    assert analysis.summary == "Support file operations"
    assert analysis.requirements == ["Document file handling"]


def test_analyze_issue_requires_provider_configuration(monkeypatch) -> None:
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)

    with pytest.raises(HTTPException) as error:
        asyncio.run(analysis_agent.analyze_issue("owner/repo", 1, "title", "", []))

    assert error.value.status_code == 503
    assert error.value.detail == (
        "AI analysis is not configured. Set LLM_API_KEY and LLM_MODEL."
    )


def test_analyze_issue_rejects_non_https_provider_url(monkeypatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_BASE_URL", "http://example.test/v1")

    with pytest.raises(HTTPException) as error:
        asyncio.run(analysis_agent.analyze_issue("owner/repo", 1, "title", "", []))

    assert error.value.status_code == 503


@pytest.mark.parametrize(
    ("status_code", "message"),
    [(401, "rejected the API key"), (403, "denied access")],
)
def test_provider_authentication_errors_are_distinguished(monkeypatch, status_code, message):
    monkeypatch.setenv("LLM_API_KEY", "sensitive-test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_BASE_URL", "https://api.openai.com/v1")
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status_code, request=request)
    )
    async_client = httpx.AsyncClient

    def create_client(*args, **kwargs):
        return async_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr(llm_client.httpx, "AsyncClient", create_client)
    with pytest.raises(HTTPException) as error:
        asyncio.run(llm_client.complete_json([], max_tokens=10))
    assert message in error.value.detail
    assert "sensitive-test-key" not in error.value.detail


@pytest.mark.parametrize("status_code", [400, 404, 500])
def test_provider_failure_reports_status_without_exposing_response(
    monkeypatch, status_code
):
    monkeypatch.setenv("LLM_API_KEY", "sensitive-test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_BASE_URL", "https://api.openai.com/v1")
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            status_code, request=request, text="sensitive provider response"
        )
    )
    async_client = httpx.AsyncClient

    def create_client(*args, **kwargs):
        return async_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr(llm_client.httpx, "AsyncClient", create_client)
    with pytest.raises(HTTPException) as error:
        asyncio.run(llm_client.complete_json([], max_tokens=10))

    assert error.value.status_code == 502
    assert f"HTTP {status_code}" in error.value.detail
    assert "sensitive" not in error.value.detail


def test_provider_unavailable_has_actionable_error(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sensitive-test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_BASE_URL", "https://api.openai.com/v1")
    transport = httpx.MockTransport(
        lambda request: httpx.Response(503, request=request)
    )
    async_client = httpx.AsyncClient

    def create_client(*args, **kwargs):
        return async_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr(llm_client.httpx, "AsyncClient", create_client)
    with pytest.raises(HTTPException) as error:
        asyncio.run(llm_client.complete_json([], max_tokens=10))

    assert error.value.status_code == 503
    assert "service unavailable" in error.value.detail
    assert "Try again later" in error.value.detail


@pytest.mark.parametrize(
    ("exception_type", "message"),
    [
        (httpx.ReadTimeout, "request timed out"),
        (httpx.ConnectError, "Unable to reach"),
    ],
)
def test_provider_transport_errors_are_distinguished(monkeypatch, exception_type, message):
    monkeypatch.setenv("LLM_API_KEY", "sensitive-test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_BASE_URL", "https://api.openai.com/v1")

    def fail(request):
        raise exception_type("sensitive exception", request=request)

    transport = httpx.MockTransport(fail)
    async_client = httpx.AsyncClient

    def create_client(*args, **kwargs):
        return async_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr(llm_client.httpx, "AsyncClient", create_client)
    with pytest.raises(HTTPException) as error:
        asyncio.run(llm_client.complete_json([], max_tokens=10))

    assert message in error.value.detail
    assert "sensitive" not in error.value.detail
