from __future__ import annotations

import os
from typing import Optional

import httpx

from app.llm.base import LLMConfigError, LLMProviderError, LLMResponse, RateLimitError

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"


async def generate_groq(
    system_prompt: str,
    user_prompt: str,
    agent: str,
    json_mode: bool = False,
    api_key_override: Optional[str] = None,
    model_override: Optional[str] = None,
) -> LLMResponse:
    api_key = (api_key_override or os.getenv("GROQ_API_KEY", "")).strip()
    model = (model_override or os.getenv("GROQ_MODEL", "")).strip()

    if not api_key:
        raise LLMConfigError("GROQ_API_KEY is not set (configure in backend/.env or pass BYOK key)")
    if not model:
        raise LLMConfigError("GROQ_MODEL is not set in backend/.env")

    payload: dict[str, object] = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=60.0, trust_env=False) as client:
            resp = await client.post(GROQ_API_URL, headers=headers, json=payload)
    except httpx.HTTPError as exc:
        raise LLMProviderError(f"Groq request failed ({agent}): {exc}") from exc

    if resp.status_code == 429:
        raise RateLimitError(f"Groq rate limited (429): {resp.text[:300]}")
    if resp.status_code in (401, 403):
        raise LLMConfigError(f"Groq authentication failed ({resp.status_code}): check GROQ_API_KEY")
    if resp.status_code >= 400:
        raise LLMProviderError(f"Groq returned HTTP {resp.status_code} ({agent}): {resp.text[:400]}")

    data = resp.json()
    choices = data.get("choices") or []
    text = ""
    if choices:
        text = str(choices[0].get("message", {}).get("content", "") or "")

    usage = data.get("usage") or {}
    total_tokens = int(usage.get("total_tokens", 0) or 0)
    if total_tokens == 0:
        total_tokens = int(usage.get("prompt_tokens", 0) or 0) + int(usage.get("completion_tokens", 0) or 0)

    return LLMResponse(
        text=text,
        usage_tokens=total_tokens,
        provider="groq",
        model=model,
    )
