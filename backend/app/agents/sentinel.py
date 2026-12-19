from __future__ import annotations

from typing import Awaitable, Callable, Optional
from pydantic import BaseModel, Field

from app.agents.common import call_structured_llm
from app.budget import FreeBudget
from app.llm.base import RuntimeLLMConfig

SENTINEL_SYSTEM_PROMPT = """You are Sentinel, the Tester & Verifier in DevPilot.
Analyze the deterministic test failure output and suggest a concise fix strategy for Samurai.
You do NOT determine whether tests passed or failed (the test runner exit code decides that).

Respond ONLY with valid JSON matching this schema:
{
  "summary": "short diagnosis of what failed",
  "suggested_fix_hint": "actionable strategy adjustment for Samurai",
  "unverified_claims": ["any unverified hypothesis about root cause or runtime impact"]
}"""


class SentinelAnalysis(BaseModel):
    summary: str
    suggested_fix_hint: str
    unverified_claims: list[str] = Field(default_factory=list)


async def analyze_test_failure(
    test_command: str,
    exit_code: int,
    output: str,
    budget: Optional[FreeBudget] = None,
    llm_config: Optional[RuntimeLLMConfig] = None,
    on_budget_update: Optional[Callable[[dict[str, object]], Awaitable[None] | None]] = None,
) -> SentinelAnalysis:
    user_prompt = (
        f"TEST COMMAND: {test_command}\n"
        f"EXIT CODE: {exit_code}\n"
        f"OUTPUT:\n{output[-2000:]}"
    )
    return await call_structured_llm(
        system_prompt=SENTINEL_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=SentinelAnalysis,
        agent="sentinel",
        budget=budget,
        llm_config=llm_config,
        on_budget_update=on_budget_update,
    )
