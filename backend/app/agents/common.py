from __future__ import annotations

import json
import re
from typing import Awaitable, Callable, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from app.budget import FreeBudget
from app.llm.base import LLMProviderError, RuntimeLLMConfig, call_llm

T = TypeVar("T", bound=BaseModel)


def extract_json_text(raw: str) -> str:
    text = raw.strip()
    fence_match = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return text


async def call_structured_llm(
    system_prompt: str,
    user_prompt: str,
    response_model: Type[T],
    agent: str,
    budget: Optional[FreeBudget] = None,
    llm_config: Optional[RuntimeLLMConfig] = None,
    on_budget_update: Optional[Callable[[dict[str, object]], Awaitable[None] | None]] = None,
) -> T:
    """Call LLM expecting JSON matching response_model; retries once on parse/validation error."""
    prompt = user_prompt
    last_err: Optional[Exception] = None

    for attempt in range(2):
        resp = await call_llm(
            system_prompt=system_prompt,
            user_prompt=prompt,
            agent=agent,
            budget=budget,
            json_mode=True,
            llm_config=llm_config,
            on_budget_update=on_budget_update,
        )
        cleaned = extract_json_text(resp.text)
        try:
            data = json.loads(cleaned)
            return response_model.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as exc:
            last_err = exc
            if attempt == 0:
                prompt = (
                    f"{user_prompt}\n\n"
                    f"PREVIOUS OUTPUT FAILED VALIDATION:\n{exc}\n\n"
                    "Respond ONLY with valid JSON matching the exact requested schema."
                )
            else:
                break

    raise LLMProviderError(f"{agent} structured output failed validation after retry: {last_err}")
