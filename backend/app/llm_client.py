import json
import os
from typing import Dict, List
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.get("/status")
def provider_status() -> dict[str, object]:
    try:
        _provider_settings()
    except HTTPException as exc:
        return {"configured": False, "message": exc.detail}
    return {
        "configured": True,
        "message": "AI settings are loaded; provider access has not been verified.",
    }


def _provider_settings() -> tuple[str, str, str]:
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    base_url = os.getenv(
        "LLM_API_BASE_URL", "https://api.openai.com/v1"
    ).strip().rstrip("/")
    if not api_key or not model:
        raise HTTPException(
            status_code=503,
            detail="AI analysis is not configured. Set LLM_API_KEY and LLM_MODEL.",
        )

    try:
        parsed_url = urlsplit(base_url)
        port = parsed_url.port
    except ValueError as exc:
        raise HTTPException(
            status_code=503, detail="The configured AI provider URL is invalid."
        ) from exc
    if (
        parsed_url.scheme != "https"
        or not parsed_url.hostname
        or port not in (None, 443)
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise HTTPException(
            status_code=503,
            detail="The AI provider URL must be a credential-free HTTPS URL.",
        )
    return api_key, model, base_url


async def complete_json(
    messages: List[Dict[str, str]], max_tokens: int
) -> Dict[str, object]:
    api_key, model, base_url = _provider_settings()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(180.0, connect=10.0), follow_redirects=False
        ) as client:
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "temperature": 0.1,
                    "max_tokens": max_tokens,
                    "response_format": {"type": "json_object"},
                    "messages": messages,
                },
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=502,
            detail="The AI provider request timed out. Try again or choose a faster model.",
        ) from exc
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=502, detail="Unable to reach the configured AI provider."
        ) from exc

    if response.status_code == 401:
        raise HTTPException(
            status_code=503,
            detail="The AI provider rejected the API key. Check the key and provider URL.",
        )
    if response.status_code == 403:
        raise HTTPException(
            status_code=503,
            detail="The AI provider denied access. Check key permissions, model access, and provider URL.",
        )
    if response.status_code == 429:
        raise HTTPException(
            status_code=503,
            detail="The AI provider rate limit was reached. Try again later.",
        )
    if response.status_code == 503:
        raise HTTPException(
            status_code=503,
            detail="The AI provider returned HTTP 503 (service unavailable). Try again later.",
        )
    if not response.is_success:
        raise HTTPException(
            status_code=502,
            detail=(
                f"The AI provider could not complete this request "
                f"(HTTP {response.status_code}). Check the model, provider URL, "
                "and provider service status."
            ),
        )

    try:
        provider_result = response.json()
        content = provider_result["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise TypeError("AI response content must be text.")
        parsed_content = json.loads(content)
        if not isinstance(parsed_content, dict):
            raise TypeError("AI response must be a JSON object.")
        return parsed_content
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(
            status_code=502,
            detail="The AI provider returned an invalid structured response.",
        ) from exc
