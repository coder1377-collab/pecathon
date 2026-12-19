from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from app.budget import BudgetExhaustedError, FreeBudget


class LLMConfigError(RuntimeError):
    """Raised when required provider configuration (API key or model name) is missing."""


class RateLimitError(RuntimeError):
    """Raised when an upstream LLM provider returns HTTP 429 or quota exhaustion."""


class LLMProviderError(RuntimeError):
    """Raised on non-retryable LLM provider errors."""


@dataclass
class LLMResponse:
    text: str
    usage_tokens: int
    provider: str
    model: str


@dataclass
class RuntimeLLMConfig:
    """In-memory per-mission LLM configuration (supports zero-persistence BYOK)."""

    provider: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None

    @property
    def is_byok(self) -> bool:
        return bool(self.api_key and self.api_key.strip())


def _has_server_provider_config(provider: str) -> bool:
    if provider == "gemini":
        return bool(os.getenv("GEMINI_API_KEY", "").strip() and os.getenv("GEMINI_MODEL", "").strip())
    if provider == "groq":
        return bool(os.getenv("GROQ_API_KEY", "").strip() and os.getenv("GROQ_MODEL", "").strip())
    return False


def _get_runner(provider: str):
    if provider == "gemini":
        from app.llm.gemini import generate_gemini

        return generate_gemini
    if provider == "groq":
        from app.llm.groq import generate_groq

        return generate_groq
    if provider == "mock":
        from app.llm.mock import generate_mock

        return generate_mock
    raise LLMConfigError(f"Unsupported LLM_PROVIDER '{provider}'. Expected gemini, groq, or mock.")


async def _invoke_with_backoff(
    provider: str,
    system_prompt: str,
    user_prompt: str,
    agent: str,
    json_mode: bool,
    budget: Optional[FreeBudget],
    api_key_override: Optional[str],
    model_override: Optional[str],
) -> LLMResponse:
    runner = _get_runner(provider)
    max_attempts = 3
    last_error: Optional[Exception] = None

    for attempt in range(max_attempts):
        if budget is not None:
            await budget.wait_turn()

        try:
            if provider == "mock":
                return await runner(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    agent=agent,
                    json_mode=json_mode,
                )
            return await runner(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                agent=agent,
                json_mode=json_mode,
                api_key_override=api_key_override,
                model_override=model_override,
            )
        except RateLimitError as exc:
            last_error = exc
            if attempt >= max_attempts - 1:
                raise BudgetExhaustedError(
                    f"Provider '{provider}' returned 429/quota error after {max_attempts} attempts: {exc}"
                ) from exc
            base = budget.backoff_base_seconds if budget is not None else 1.0
            await asyncio.sleep(base * (2**attempt))

    raise BudgetExhaustedError(f"LLM call failed after {max_attempts} attempts: {last_error}")


async def call_llm(
    system_prompt: str,
    user_prompt: str,
    agent: str = "orchestrator",
    budget: Optional[FreeBudget] = None,
    json_mode: bool = False,
    provider_override: Optional[str] = None,
    llm_config: Optional[RuntimeLLMConfig] = None,
    on_budget_update: Optional[Callable[[dict[str, object]], Awaitable[None] | None]] = None,
) -> LLMResponse:
    """Provider-agnostic LLM interface supporting Gemini, Groq, optional server fallback, and in-memory BYOK."""
    raw_provider = (
        provider_override
        or (llm_config.provider if llm_config else None)
        or os.getenv("LLM_PROVIDER", "gemini")
    )
    primary = raw_provider.strip().lower()
    api_key_override = llm_config.api_key.strip() if (llm_config and llm_config.api_key) else None
    model_override = llm_config.model.strip() if (llm_config and llm_config.model) else None

    providers_to_try = [primary]
    # Automatic server-key fallback between gemini <-> groq when not using explicit BYOK key
    if not api_key_override and not provider_override and primary in ("gemini", "groq"):
        fallback = "groq" if primary == "gemini" else "gemini"
        if _has_server_provider_config(fallback):
            providers_to_try.append(fallback)

    response: Optional[LLMResponse] = None
    last_exc: Optional[Exception] = None

    for idx, prov in enumerate(providers_to_try):
        try:
            response = await _invoke_with_backoff(
                provider=prov,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                agent=agent,
                json_mode=json_mode,
                budget=budget,
                api_key_override=api_key_override if idx == 0 else None,
                model_override=model_override if idx == 0 else None,
            )
            break
        except (BudgetExhaustedError, LLMConfigError) as exc:
            last_exc = exc
            if idx < len(providers_to_try) - 1:
                continue
            raise

    assert response is not None, f"Unexpected failure without response: {last_exc}"

    tokens = response.usage_tokens
    if tokens <= 0:
        tokens = max(1, (len(system_prompt) + len(user_prompt) + len(response.text)) // 4)
        response.usage_tokens = tokens

    if budget is not None:
        budget.record_usage(tokens, agent=agent)
        if on_budget_update is not None:
            event_payload = budget.to_event_data()
            event_payload["provider"] = response.provider
            event_payload["byok"] = bool(api_key_override)
            maybe_coro = on_budget_update(event_payload)
            if asyncio.iscoroutine(maybe_coro):
                await maybe_coro

    return response
