from __future__ import annotations

from typing import Awaitable, Callable, Optional
from pydantic import BaseModel, Field

from app.agents.common import call_structured_llm
from app.budget import FreeBudget
from app.llm.base import RuntimeLLMConfig

SAMURAI_SYSTEM_PROMPT = """You are Samurai, the Lead Coder in DevPilot.
Your job is to implement minimal, clean, correct edits or new files for the provided repository.

Respond ONLY with valid JSON matching this schema:
{
  "summary": "brief description of edits made",
  "edits": [
    {"path": "relative/path/to/file", "new_content": "complete file contents"}
  ],
  "unverified_claims": ["any unverified assumption about scale, latency, or edge cases"]
}
Rules:
- Edit existing files OR create new files (e.g. index.html, modules, tests) required to fulfill the objective, always using relative paths.
- Provide the FULL file content in new_content (not a partial snippet).
- Never hardcode API keys, secrets, or credentials."""


class FileEdit(BaseModel):
    path: str = Field(..., min_length=1)
    new_content: str


class SamuraiEditPlan(BaseModel):
    summary: str
    edits: list[FileEdit] = Field(default_factory=list)
    unverified_claims: list[str] = Field(default_factory=list)


async def run_samurai(
    objective: str,
    relevant_files: dict[str, str],
    failure_output: Optional[str] = None,
    security_findings: Optional[str] = None,
    operator_notes: Optional[str] = None,
    retry_index: int = 0,
    budget: Optional[FreeBudget] = None,
    llm_config: Optional[RuntimeLLMConfig] = None,
    on_budget_update: Optional[Callable[[dict[str, object]], Awaitable[None] | None]] = None,
) -> SamuraiEditPlan:
    parts = [f"OBJECTIVE: {objective}"]
    if retry_index > 0:
        parts.append(f"RETRY ATTEMPT: {retry_index}/3")
    if failure_output:
        parts.append(f"TEST FAILURE OUTPUT:\n{failure_output[-2000:]}")
    if security_findings:
        parts.append(f"SECURITY FINDINGS TO FIX:\n{security_findings}")
    if operator_notes:
        parts.append(f"OPERATOR GUIDANCE:\n{operator_notes}")

    parts.append("RELEVANT FILES:")
    for rel_path, content in relevant_files.items():
        parts.append(f"--- FILE: {rel_path} ---\n{content[:4000]}\n--- END FILE ---")

    return await call_structured_llm(
        system_prompt=SAMURAI_SYSTEM_PROMPT,
        user_prompt="\n\n".join(parts),
        response_model=SamuraiEditPlan,
        agent="samurai",
        budget=budget,
        llm_config=llm_config,
        on_budget_update=on_budget_update,
    )
