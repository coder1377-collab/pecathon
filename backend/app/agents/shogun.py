from __future__ import annotations

from typing import Awaitable, Callable, Optional
from pydantic import BaseModel, Field

from app.agents.common import call_structured_llm
from app.budget import FreeBudget
from app.llm.base import RuntimeLLMConfig
from app.models import PlanTask
from app.tools import ProjectContext

SHOGUN_SYSTEM_PROMPT = """You are Shogun, the lead Planner & Strategist in DevPilot.
Given a mission objective, repository context, and baseline test status, decompose the work into a concise plan.

Respond ONLY with valid JSON matching this schema:
{
  "goal": "string",
  "acceptanceCriteria": ["string", ...],
  "tasks": [
    {"id": "t1", "title": "string", "status": "pending|in_progress|completed|failed", "assignee": "shogun|samurai|sentinel|shadow|orchestrator"}
  ],
  "riskAssessment": "string",
  "unverifiedClaims": ["any theoretical estimate or assumption you made without executing code"]
}
Keep tasks to 3-5 concrete steps. Never claim tests passed unless verified externally."""


class ShogunPlan(BaseModel):
    goal: str
    acceptanceCriteria: list[str] = Field(default_factory=list)
    tasks: list[PlanTask] = Field(default_factory=list)
    riskAssessment: str = "Standard engineering risk"
    unverifiedClaims: list[str] = Field(default_factory=list)


async def run_shogun(
    title: str,
    objective: str,
    context: ProjectContext,
    baseline_summary: str,
    budget: Optional[FreeBudget] = None,
    llm_config: Optional[RuntimeLLMConfig] = None,
    on_budget_update: Optional[Callable[[dict[str, object]], Awaitable[None] | None]] = None,
) -> ShogunPlan:
    files_preview = "\n".join(f"- {f}" for f in context.key_files[:25])
    user_prompt = (
        f"MISSION TITLE: {title}\n"
        f"OBJECTIVE: {objective}\n"
        f"DETECTED LANGUAGE: {context.language} ({context.framework})\n"
        f"TEST COMMAND: {' '.join(context.test_command) if context.test_command else 'none'}\n"
        f"BASELINE TEST STATUS:\n{baseline_summary}\n\n"
        f"FILES:\n{files_preview}\n\n"
        f"README EXCERPT:\n{context.readme_excerpt[:600]}"
    )
    return await call_structured_llm(
        system_prompt=SHOGUN_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=ShogunPlan,
        agent="shogun",
        budget=budget,
        llm_config=llm_config,
        on_budget_update=on_budget_update,
    )
