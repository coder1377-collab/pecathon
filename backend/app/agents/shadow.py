from __future__ import annotations

from typing import Awaitable, Callable, Literal, Optional
from pydantic import BaseModel, Field

from app.agents.common import call_structured_llm
from app.budget import FreeBudget
from app.llm.base import RuntimeLLMConfig

SHADOW_SYSTEM_PROMPT = """You are Shadow, the Security & Code Reviewer in DevPilot.
Review the unified diff for security issues (hardcoded secrets, injection, unsafe execution) or critical bugs.

Respond ONLY with valid JSON matching this schema:
{
  "summary": "brief security review summary",
  "findings": [
    {
      "severity": "critical|high|medium|low",
      "category": "security|correctness|performance|style",
      "file": "relative/path",
      "line": 1,
      "rule": "CWE or rule name",
      "description": "concise issue description",
      "evidence": "relevant snippet"
    }
  ],
  "unverified_claims": ["any unverified security/correctness assumption"]
}
Only report genuine issues visible in the diff. If clean, return an empty findings list."""


class ShadowFindingItem(BaseModel):
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    category: Literal["security", "correctness", "performance", "style"] = "security"
    file: str
    line: int = 1
    rule: str = "LLM-REVIEW"
    description: str
    evidence: str = ""


class ShadowReview(BaseModel):
    summary: str
    findings: list[ShadowFindingItem] = Field(default_factory=list)
    unverified_claims: list[str] = Field(default_factory=list)


async def run_shadow_review(
    diff_text: str,
    deterministic_findings_summary: str,
    budget: Optional[FreeBudget] = None,
    llm_config: Optional[RuntimeLLMConfig] = None,
    on_budget_update: Optional[Callable[[dict[str, object]], Awaitable[None] | None]] = None,
) -> ShadowReview:
    user_prompt = (
        f"DETERMINISTIC SECRET SCANNER RESULTS:\n{deterministic_findings_summary or 'None'}\n\n"
        f"UNIFIED DIFF TO REVIEW:\n{diff_text[:4500] or '(no diff)'}"
    )
    return await call_structured_llm(
        system_prompt=SHADOW_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=ShadowReview,
        agent="shadow",
        budget=budget,
        llm_config=llm_config,
        on_budget_update=on_budget_update,
    )
