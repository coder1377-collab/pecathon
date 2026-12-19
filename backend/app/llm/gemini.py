from __future__ import annotations

import asyncio
import os
from typing import Optional

from app.llm.base import LLMConfigError, LLMProviderError, LLMResponse, RateLimitError


async def generate_gemini(
    system_prompt: str,
    user_prompt: str,
    agent: str,
    json_mode: bool = False,
    api_key_override: Optional[str] = None,
    model_override: Optional[str] = None,
) -> LLMResponse:
    api_key = (api_key_override or os.getenv("GEMINI_API_KEY", "")).strip()
    model = (model_override or os.getenv("GEMINI_MODEL", "")).strip()

    if not api_key:
        raise LLMConfigError("GEMINI_API_KEY is not set (configure in backend/.env or pass BYOK key)")
    if not model:
        raise LLMConfigError("GEMINI_MODEL is not set in backend/.env")

    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise LLMConfigError("google-genai package is not installed") from exc

    def _call_sync() -> LLMResponse:
        client = genai.Client(api_key=api_key)
        config_kwargs: dict[str, object] = {
            "system_instruction": system_prompt,
            "temperature": 0.2,
        }
        if json_mode:
            config_kwargs["response_mime_type"] = "application/json"

        config = types.GenerateContentConfig(**config_kwargs)
        resp = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=config,
        )
        text = resp.text or ""
        usage = getattr(resp, "usage_metadata", None)
        total_tokens = 0
        if usage is not None:
            total_tokens = int(getattr(usage, "total_token_count", 0) or 0)
            if total_tokens == 0:
                prompt_t = int(getattr(usage, "prompt_token_count", 0) or 0)
                cand_t = int(getattr(usage, "candidates_token_count", 0) or 0)
                total_tokens = prompt_t + cand_t
        return LLMResponse(
            text=text,
            usage_tokens=total_tokens,
            provider="gemini",
            model=model,
        )

    try:
        return await asyncio.to_thread(_call_sync)
    except Exception as exc:
        msg = str(exc).lower()
        status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        if status_code == 429 or "429" in msg or "resource_exhausted" in msg or "quota" in msg or "rate limit" in msg:
            raise RateLimitError(str(exc)) from exc
        if status_code in (401, 403) or "api key not valid" in msg or "permission_denied" in msg:
            raise LLMConfigError(f"Gemini authentication failed ({agent}): check GEMINI_API_KEY") from exc
        raise LLMProviderError(f"Gemini request failed ({agent}): {exc}") from exc
