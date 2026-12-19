from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any, Optional

from app import db
from app.agents import (
    analyze_test_failure,
    run_samurai,
    run_shadow_review,
    run_shogun,
)
from app.budget import BudgetExhaustedError, FreeBudget
from app.event_bus import EventBus
from app.llm.base import LLMConfigError, LLMProviderError, RuntimeLLMConfig
from app.models import ApprovalRequest
from app.tools import (
    ProjectContext,
    SandboxWorkspace,
    SecretFinding,
    clone_git_repo_to_temp,
    derive_repo_label,
    is_git_url,
    parse_github_owner_repo,
    parse_test_counts,
    push_changes_to_github,
)

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIFF_PATH = REPO_ROOT / "public" / "runs" / "mission_001" / "changes.diff"
MAX_RETRIES = 3
DEFAULT_RESERVE_TOKENS = 30_000


class MissionOrchestrator:
    """Deterministic Python state machine orchestrating Shogun, Samurai, Sentinel, and Shadow."""

    def __init__(self, db_path: str, event_bus: EventBus) -> None:
        self.db_path = db_path
        self.event_bus = event_bus
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._approval_futures: dict[str, dict[str, asyncio.Future[ApprovalRequest]]] = {}
        self._clarification_futures: dict[str, dict[str, asyncio.Future[str]]] = {}
        self._instructions: dict[str, list[str]] = {}

    def ensure_seed_mission(self) -> None:
        """Seed mission_001 metadata so the default UI mission exists on startup."""
        if db.get_mission(self.db_path, "mission_001") is None:
            target_repo = os.getenv("TARGET_REPO_PATH", "").strip()
            repo_label = Path(target_repo).name if target_repo else "acme-corp/billing-service"
            diff_text = SAMPLE_DIFF_PATH.read_text(encoding="utf-8") if (not target_repo and SAMPLE_DIFF_PATH.exists()) else ""
            db.create_mission(
                db_path=self.db_path,
                mission_id="mission_001",
                title="Fix Stripe Webhook Idempotency & Auth Leak",
                objective="Resolve duplicate event race conditions in webhook receiver and patch security vulnerabilities.",
                repo=repo_label,
                status="active",
                diff_text=diff_text,
                user_id="usr_lead_01",
            )

    def ensure_started_if_empty(self, mission_id: str) -> None:
        """Start mission on first SSE connection if no events have been recorded yet."""
        existing_task = self._tasks.get(mission_id)
        if existing_task and not existing_task.done():
            return
        mission = db.get_mission(self.db_path, mission_id)
        if not mission:
            return
        existing = db.get_events_since(self.db_path, mission_id, after_seq=0)
        if not existing and mission.status == "active":
            self.start_mission(
                mission_id=mission.id,
                title=mission.title,
                objective=mission.objective,
                user_id=mission.user_id,
                repo_url=mission.repo_url,
            )

    def start_mission(
        self,
        mission_id: str,
        title: str,
        objective: str,
        user_id: Optional[str] = None,
        llm_config: Optional[RuntimeLLMConfig] = None,
        budget: Optional[FreeBudget] = None,
        repo_url: Optional[str] = None,
        github_token: Optional[str] = None,
    ) -> None:
        existing_task = self._tasks.get(mission_id)
        if existing_task and not existing_task.done():
            return

        task = asyncio.create_task(
            self._run_mission(
                mission_id=mission_id,
                title=title,
                objective=objective,
                user_id=user_id,
                llm_config=llm_config,
                budget=budget or FreeBudget(),
                repo_url=repo_url,
                github_token=github_token,
            )
        )
        self._tasks[mission_id] = task

    def _emit_budget_callback(self, mission_id: str, user_id: Optional[str], is_byok: bool):
        def _cb(budget_data: dict[str, Any]) -> None:
            if user_id and not is_byok:
                user = db.get_user_by_id(self.db_path, user_id)
                if user is not None:
                    budget_data["walletBalance"] = user.tokenBalance
            self.event_bus.publish(mission_id, "budget_update", "orchestrator", budget_data)

        return _cb

    def _pop_instructions(self, mission_id: str) -> str:
        items = self._instructions.pop(mission_id, [])
        return "\n".join(f"- {item}" for item in items)

    async def _step_delay(self) -> None:
        delay = float(os.getenv("MOCK_EVENT_DELAY_SECONDS", "0.25"))
        if delay > 0:
            await asyncio.sleep(delay)

    def _select_relevant_files(self, workspace: SandboxWorkspace, max_files: int = 6) -> dict[str, str]:
        files = workspace.list_files(".")
        selected: dict[str, str] = {}
        ordered = sorted(files, key=lambda p: ("test" in p.lower(), len(p), p))
        for rel in ordered:
            if len(selected) >= max_files:
                break
            try:
                content = workspace.read_file(rel)
                if len(content) <= 12_000:
                    selected[rel] = content
            except Exception:
                continue
        return selected

    async def _await_approval(
        self,
        mission_id: str,
        approval_id: str,
        summary: str,
        risk_level: str,
        files_count: int,
        additions: int,
        deletions: int,
        diff_preview: Optional[str],
        verified: bool,
    ) -> ApprovalRequest:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[ApprovalRequest] = loop.create_future()
        self._approval_futures.setdefault(mission_id, {})[approval_id] = fut

        self.event_bus.publish(
            mission_id,
            "approval_requested",
            "orchestrator",
            {
                "approvalId": approval_id,
                "summary": summary,
                "riskLevel": risk_level,
                "changesCount": {
                    "files": files_count,
                    "additions": additions,
                    "deletions": deletions,
                },
                "diffPreview": diff_preview[:1800] if diff_preview else None,
                "verified": verified,
            },
        )
        return await fut

    async def _gate_plan_and_reserve_tokens(
        self,
        mission_id: str,
        user_id: Optional[str],
        is_byok: bool,
        plan_tasks_count: int,
        files_count: int,
        budget: FreeBudget,
    ) -> tuple[bool, int]:
        """Balanced Checkpoint 1: User approves execution plan and token escrow before coding begins."""
        planned_reserve = 0
        if user_id and not is_byok:
            user = db.get_user_by_id(self.db_path, user_id)
            if user is not None:
                planned_reserve = min(DEFAULT_RESERVE_TOKENS, user.tokenBalance, budget.max_tokens)

        approval_id = "PLAN-001"
        token_msg = (
            "BYOK key active (0 account tokens deducted)"
            if is_byok
            else f"reserves up to {planned_reserve:,} account tokens (unused tokens refunded)"
        )
        decision = await self._await_approval(
            mission_id=mission_id,
            approval_id=approval_id,
            summary=f"Checkpoint 1 — Approve Shogun plan ({plan_tasks_count} tasks) & {token_msg}.",
            risk_level="low",
            files_count=files_count,
            additions=0,
            deletions=0,
            diff_preview=None,
            verified=True,
        )

        if decision.decision != "approved":
            self.event_bus.publish(
                mission_id,
                "approval_rejected",
                "orchestrator",
                {
                    "approvalId": approval_id,
                    "rejectedBy": "Human Operator",
                    "reason": decision.notes or "Plan rejected by operator before repo edits",
                },
            )
            self.event_bus.publish(
                mission_id,
                "mission_escalated",
                "orchestrator",
                {
                    "attemptCount": 0,
                    "maxAttempts": MAX_RETRIES,
                    "reason": "Plan rejected by operator",
                    "blockerDetails": decision.notes or "Operator declined plan execution.",
                    "suggestedHumanAction": "Start a new mission with adjusted objective or instructions.",
                },
            )
            return False, 0

        actual_reserved = 0
        if user_id and not is_byok and planned_reserve > 0:
            actual_reserved = db.reserve_user_tokens(self.db_path, user_id, mission_id, planned_reserve)
            if actual_reserved <= 0:
                self.event_bus.publish(
                    mission_id,
                    "mission_escalated",
                    "orchestrator",
                    {
                        "attemptCount": 0,
                        "maxAttempts": MAX_RETRIES,
                        "reason": "Insufficient account token balance",
                        "blockerDetails": "Your account has 0 tokens remaining.",
                        "suggestedHumanAction": "Provide a Gemini or Groq BYOK key when starting a mission.",
                    },
                )
                return False, 0
            budget.max_tokens = min(budget.max_tokens, budget.used_tokens + actual_reserved)

        self.event_bus.publish(
            mission_id,
            "approval_granted",
            "orchestrator",
            {
                "approvalId": approval_id,
                "approvedBy": "Human Operator",
                "notes": decision.notes or (
                    f"Plan approved ({actual_reserved:,} tokens reserved in escrow)"
                    if actual_reserved > 0
                    else "Plan approved (BYOK mode)"
                ),
            },
        )
        return True, actual_reserved

    async def _run_mission(
        self,
        mission_id: str,
        title: str,
        objective: str,
        user_id: Optional[str],
        llm_config: Optional[RuntimeLLMConfig],
        budget: FreeBudget,
        repo_url: Optional[str] = None,
        github_token: Optional[str] = None,
    ) -> None:
        started_at = time.monotonic()
        is_byok = bool(llm_config and llm_config.is_byok)
        effective_gh_token = (github_token or os.getenv("GITHUB_TOKEN", "")).strip() or None
        provider = (
            (llm_config.provider if (llm_config and llm_config.provider) else None)
            or os.getenv("LLM_PROVIDER", "gemini")
        ).strip().lower()
        target_repo_raw = (repo_url or os.getenv("TARGET_REPO_PATH", "")).strip()
        test_command_raw = os.getenv("TEST_COMMAND", "").strip() or None

        reserved_tokens = 0
        cloned_repo_dir: Optional[Path] = None
        workspace: Optional[SandboxWorkspace] = None
        retry_count = 0
        iterations = 1

        try:
            # Verify user has tokens when not using BYOK
            if user_id and not is_byok:
                user = db.get_user_by_id(self.db_path, user_id)
                if user is not None and user.tokenBalance <= 0:
                    self.event_bus.publish(
                        mission_id,
                        "mission_escalated",
                        "orchestrator",
                        {
                            "attemptCount": 0,
                            "maxAttempts": MAX_RETRIES,
                            "reason": "Account token balance exhausted",
                            "blockerDetails": f"User {user.email} has 0 tokens remaining.",
                            "suggestedHumanAction": "Supply a personal Gemini or Groq BYOK API key to continue.",
                        },
                    )
                    return

            # Offline mock state-machine path when no TARGET_REPO_PATH is configured
            if provider == "mock" and not target_repo_raw:
                reserved_tokens = await self._run_offline_mock_state_machine(
                    mission_id=mission_id,
                    title=title,
                    objective=objective,
                    user_id=user_id,
                    is_byok=is_byok,
                    llm_config=llm_config,
                    budget=budget,
                    started_at=started_at,
                )
                return

            if not target_repo_raw:
                self.event_bus.publish(
                    mission_id,
                    "mission_escalated",
                    "orchestrator",
                    {
                        "attemptCount": 0,
                        "maxAttempts": MAX_RETRIES,
                        "reason": "TARGET_REPO_PATH is not configured",
                        "blockerDetails": f"LLM_PROVIDER={provider} requires TARGET_REPO_PATH in backend/.env.",
                        "suggestedHumanAction": "Set TARGET_REPO_PATH (and optionally TEST_COMMAND) in backend/.env and start a new mission.",
                    },
                )
                return

            unverified_claims: list[str] = []
            verified_outcomes: list[str] = []

            # 1. Validate target repo (or shallow-clone HTTP(S) git link) & copy to isolated sandbox
            if is_git_url(target_repo_raw):
                self.event_bus.publish(
                    mission_id,
                    "tool_called",
                    "orchestrator",
                    {
                        "tool": "git_clone",
                        "args": {"url": target_repo_raw},
                        "intent": "Shallow-clone target repository into isolated sandbox",
                    },
                )
                cloned_repo_dir = await asyncio.to_thread(clone_git_repo_to_temp, target_repo_raw, effective_gh_token)
                self.event_bus.publish(
                    mission_id,
                    "tool_result",
                    "orchestrator",
                    {
                        "tool": "git_clone",
                        "output": f"Cloned {derive_repo_label(target_repo_raw)} into temporary sandbox.",
                        "exitCode": 0,
                        "verified": True,
                    },
                )
                repo_source_path = cloned_repo_dir
                repo_display = derive_repo_label(target_repo_raw)
            else:
                repo_source_path = Path(target_repo_raw)
                repo_display = derive_repo_label(target_repo_raw)

            workspace = SandboxWorkspace(repo_source_path, configured_test_command=test_command_raw)
            context = workspace.detect_project_context()
            db.update_mission_files(self.db_path, mission_id, workspace.snapshot_files_metadata())
            has_test_runner = bool(context.test_command)
            test_cmd_str = " ".join(context.test_command) if context.test_command else "static_verify"

            self.event_bus.publish(
                mission_id,
                "mission_started",
                "orchestrator",
                {
                    "missionId": mission_id,
                    "title": title,
                    "objective": objective,
                    "repo": repo_display,
                    "branch": "sandbox/temp-copy",
                    "commit": "baseline",
                    "context": (
                        f"Language: {context.language} ({context.framework}) | "
                        f"Verification: {test_cmd_str if has_test_runner else 'static file & syntax checks'} | "
                        f"Provider: {provider}{' (BYOK)' if is_byok else ''}"
                    ),
                },
            )

            # 2. Baseline verification on unmodified copy
            if has_test_runner:
                self.event_bus.publish(
                    mission_id,
                    "tool_called",
                    "sentinel",
                    {
                        "tool": test_cmd_str,
                        "args": {"phase": "baseline"},
                        "intent": "Validate baseline test suite on unmodified sandbox copy",
                    },
                )
                baseline_res = await asyncio.to_thread(workspace.run_tests)
                b_passed, b_failed, b_total = parse_test_counts(baseline_res.output, baseline_res.exit_code)
                baseline_summary = f"exit={baseline_res.exit_code}, passed={b_passed}, failed={b_failed}, total={b_total}"
                baseline_output = baseline_res.output
                baseline_failed = baseline_res.exit_code != 0

                if baseline_res.exit_code == 127:
                    self.event_bus.publish(
                        mission_id,
                        "mission_escalated",
                        "orchestrator",
                        {
                            "attemptCount": 0,
                            "maxAttempts": MAX_RETRIES,
                            "reason": f"Test executable unavailable: {context.test_command[0]}",
                            "blockerDetails": baseline_res.output,
                            "suggestedHumanAction": "Install the test runner or update TEST_COMMAND in backend/.env.",
                        },
                    )
                    return

                if baseline_res.exit_code == 0:
                    self.event_bus.publish(
                        mission_id,
                        "test_passed",
                        "sentinel",
                        {
                            "suite": f"Baseline ({test_cmd_str})",
                            "passed": b_passed,
                            "total": b_total,
                            "durationMs": baseline_res.duration_ms,
                            "verified": True,
                            "assertionsCount": b_passed,
                        },
                    )
                else:
                    self.event_bus.publish(
                        mission_id,
                        "test_failed",
                        "sentinel",
                        {
                            "suite": f"Baseline ({test_cmd_str})",
                            "passed": b_passed,
                            "failed": b_failed,
                            "total": b_total,
                            "errorSnippet": baseline_res.output.splitlines()[-1] if baseline_res.output else "Baseline test failed",
                            "output": baseline_res.output,
                            "verified": True,
                        },
                    )
            else:
                baseline_summary = f"No automated test runner detected ({len(context.key_files)} files in repo). Using deterministic file & syntax verification."
                baseline_output = baseline_summary
                baseline_failed = False
                self.event_bus.publish(
                    mission_id,
                    "tool_called",
                    "sentinel",
                    {
                        "tool": "baseline_inventory",
                        "args": {"filesCount": len(context.key_files)},
                        "intent": "Inventory repository files (no test suite present)",
                    },
                )
                self.event_bus.publish(
                    mission_id,
                    "tool_result",
                    "sentinel",
                    {
                        "tool": "baseline_inventory",
                        "output": baseline_summary,
                        "exitCode": 0,
                        "verified": True,
                    },
                )

            # 3. Shogun plans the mission
            budget_cb = self._emit_budget_callback(mission_id, user_id, is_byok)
            plan = await run_shogun(
                title=title,
                objective=objective,
                context=context,
                baseline_summary=f"{baseline_summary}\n{baseline_output[-1000:]}",
                budget=budget,
                llm_config=llm_config,
                on_budget_update=budget_cb,
            )
            unverified_claims.extend(plan.unverifiedClaims)
            self.event_bus.publish(
                mission_id,
                "plan_created",
                "shogun",
                {
                    "goal": plan.goal,
                    "acceptanceCriteria": plan.acceptanceCriteria,
                    "tasks": [t.model_dump() for t in plan.tasks],
                    "riskAssessment": plan.riskAssessment,
                },
            )

            # Balanced Checkpoint 1: Approve plan & reserve tokens
            approved_plan, reserved_tokens = await self._gate_plan_and_reserve_tokens(
                mission_id=mission_id,
                user_id=user_id,
                is_byok=is_byok,
                plan_tasks_count=len(plan.tasks),
                files_count=len(context.key_files),
                budget=budget,
            )
            if not approved_plan:
                return

            # 4. Samurai -> Sentinel -> Shadow -> Final Approval loop
            last_failure_output: Optional[str] = baseline_output if baseline_failed else None
            operator_notes: Optional[str] = self._pop_instructions(mission_id) or None
            approval_round = 1
            sec_gate_round = 1
            final_diff_text = ""
            final_changed_files: list[str] = []
            final_additions = 0
            final_deletions = 0

            while True:
                relevant_files = self._select_relevant_files(workspace)
                self.event_bus.publish(
                    mission_id,
                    "tool_called",
                    "samurai",
                    {
                        "tool": "read_files",
                        "args": {"files": list(relevant_files.keys())},
                        "intent": "Inspect relevant repository files before editing",
                    },
                )
                self.event_bus.publish(
                    mission_id,
                    "tool_result",
                    "samurai",
                    {
                        "tool": "read_files",
                        "output": f"Loaded {len(relevant_files)} files from sandbox workdir.",
                        "exitCode": 0,
                        "verified": True,
                        "affectedFiles": [],
                    },
                )

                edit_plan = await run_samurai(
                    objective=objective,
                    relevant_files=relevant_files,
                    failure_output=last_failure_output,
                    operator_notes=operator_notes,
                    retry_index=retry_count,
                    budget=budget,
                    llm_config=llm_config,
                    on_budget_update=budget_cb,
                )
                operator_notes = None
                unverified_claims.extend(edit_plan.unverified_claims)

                for edit in edit_plan.edits:
                    self.event_bus.publish(
                        mission_id,
                        "tool_called",
                        "samurai",
                        {
                            "tool": "file_write",
                            "args": {"path": edit.path},
                            "intent": edit_plan.summary,
                        },
                    )
                    try:
                        msg = workspace.write_file(edit.path, edit.new_content)
                        self.event_bus.publish(
                            mission_id,
                            "tool_result",
                            "samurai",
                            {
                                "tool": "file_write",
                                "output": msg,
                                "exitCode": 0,
                                "verified": True,
                                "affectedFiles": [edit.path],
                            },
                        )
                    except PermissionError as perm_err:
                        self.event_bus.publish(
                            mission_id,
                            "tool_result",
                            "samurai",
                            {
                                "tool": "file_write",
                                "output": f"Blocked unsafe path: {perm_err}",
                                "exitCode": 1,
                                "verified": True,
                            },
                        )

                diff_text, adds, dels, changed_files = workspace.compute_unified_diff()
                db.update_mission_diff(self.db_path, mission_id, diff_text)
                db.update_mission_files(self.db_path, mission_id, workspace.snapshot_files_metadata())

                # --- Sentinel runs real tests or deterministic static checks ---
                self.event_bus.publish(
                    mission_id,
                    "tool_called",
                    "sentinel",
                    {
                        "tool": test_cmd_str,
                        "args": {"iteration": iterations},
                        "intent": "Execute test suite to verify edits" if has_test_runner else "Verify created/modified files and syntax",
                    },
                )
                if has_test_runner:
                    test_res = await asyncio.to_thread(workspace.run_tests)
                    passed, failed, total = parse_test_counts(test_res.output, test_res.exit_code)
                    suite_name = test_cmd_str
                else:
                    test_res, passed, failed, total = await asyncio.to_thread(workspace.run_static_verification, changed_files)
                    suite_name = "Static File & Syntax Verification"

                if test_res.exit_code != 0:
                    snippet = test_res.output.splitlines()[-1] if test_res.output else "Verification failed"
                    self.event_bus.publish(
                        mission_id,
                        "test_failed",
                        "sentinel",
                        {
                            "suite": suite_name,
                            "passed": passed,
                            "failed": failed,
                            "total": total,
                            "errorSnippet": snippet,
                            "output": test_res.output,
                            "verified": True,
                        },
                    )
                    analysis = await analyze_test_failure(
                        test_command=test_cmd_str,
                        exit_code=test_res.exit_code,
                        output=test_res.output,
                        budget=budget,
                        llm_config=llm_config,
                        on_budget_update=budget_cb,
                    )
                    unverified_claims.extend(analysis.unverified_claims)

                    if retry_count >= MAX_RETRIES:
                        self.event_bus.publish(
                            mission_id,
                            "mission_escalated",
                            "orchestrator",
                            {
                                "attemptCount": retry_count,
                                "maxAttempts": MAX_RETRIES,
                                "reason": "Maximum test retries exceeded",
                                "blockerDetails": test_res.output[-1500:],
                                "suggestedHumanAction": "Inspect failing tests in the diff/terminal tabs and intervene manually.",
                            },
                        )
                        return

                    retry_count += 1
                    iterations += 1
                    extra_inst = self._pop_instructions(mission_id)
                    last_failure_output = test_res.output + (f"\nOperator notes:\n{extra_inst}" if extra_inst else "")
                    self.event_bus.publish(
                        mission_id,
                        "retry",
                        "orchestrator",
                        {
                            "retryIndex": retry_count,
                            "maxRetries": MAX_RETRIES,
                            "routedTo": "samurai",
                            "reason": f"Test failure ({failed} failed, exit {test_res.exit_code})",
                            "strategyAdjustment": analysis.suggested_fix_hint,
                        },
                    )
                    continue

                self.event_bus.publish(
                    mission_id,
                    "test_passed",
                    "sentinel",
                    {
                        "suite": suite_name,
                        "passed": passed,
                        "total": total,
                        "durationMs": test_res.duration_ms,
                        "verified": True,
                        "assertionsCount": passed,
                    },
                )
                verified_outcomes.append(
                    f"Sentinel verified: {passed}/{total} tests passed via `{test_cmd_str}` (exit 0)"
                    if has_test_runner
                    else f"Sentinel verified: {passed}/{total} file & syntax checks passed (no test suite in repo)"
                )

                # --- Shadow security scan ---
                self.event_bus.publish(
                    mission_id,
                    "tool_called",
                    "shadow",
                    {
                        "tool": "secret_scan",
                        "args": {"scope": "sandbox_workdir"},
                        "intent": "Scan repository for hardcoded secrets and security risks",
                    },
                )
                det_findings = await asyncio.to_thread(workspace.scan_secrets)
                det_summary = "\n".join(
                    f"[{f.finding_id}] {f.severity.upper()} {f.file}:{f.line} {f.rule}: {f.description}"
                    for f in det_findings
                )
                self.event_bus.publish(
                    mission_id,
                    "tool_result",
                    "shadow",
                    {
                        "tool": "secret_scan",
                        "output": det_summary or "Regex secret scanner found 0 credential issues.",
                        "exitCode": 1 if det_findings else 0,
                        "verified": True,
                    },
                )

                shadow_review = await run_shadow_review(
                    diff_text=diff_text,
                    deterministic_findings_summary=det_summary,
                    budget=budget,
                    llm_config=llm_config,
                    on_budget_update=budget_cb,
                )
                unverified_claims.extend(shadow_review.unverified_claims)

                all_findings_for_remediation: list[SecretFinding] = list(det_findings)
                for f in det_findings:
                    self.event_bus.publish(
                        mission_id,
                        "review_finding",
                        "shadow",
                        {
                            "findingId": f.finding_id,
                            "severity": f.severity,
                            "category": "security",
                            "file": f.file,
                            "line": f.line,
                            "rule": f.rule,
                            "description": f.description,
                            "evidence": f.evidence,
                            "remediationTarget": "samurai",
                        },
                    )

                for idx_llm, llm_f in enumerate(shadow_review.findings, start=1):
                    fid = f"LLM-SEC-{idx_llm:03d}"
                    self.event_bus.publish(
                        mission_id,
                        "review_finding",
                        "shadow",
                        {
                            "findingId": fid,
                            "severity": llm_f.severity,
                            "category": llm_f.category,
                            "file": llm_f.file,
                            "line": llm_f.line,
                            "rule": llm_f.rule,
                            "description": llm_f.description,
                            "evidence": llm_f.evidence,
                            "remediationTarget": "samurai",
                        },
                    )
                    all_findings_for_remediation.append(
                        SecretFinding(
                            finding_id=fid,
                            severity=llm_f.severity,
                            rule=llm_f.rule,
                            file=llm_f.file,
                            line=llm_f.line,
                            description=llm_f.description,
                            evidence=llm_f.evidence,
                        )
                    )

                if all_findings_for_remediation:
                    # Balanced Checkpoint 2: Security remediation sign-off before patching
                    sec_approval_id = f"SEC-GATE-{sec_gate_round:03d}"
                    sec_gate_round += 1
                    sec_decision = await self._await_approval(
                        mission_id=mission_id,
                        approval_id=sec_approval_id,
                        summary=f"Checkpoint 2 — Shadow flagged {len(all_findings_for_remediation)} security finding(s). Approve Samurai remediation patch?",
                        risk_level="high",
                        files_count=len({f.file for f in all_findings_for_remediation}),
                        additions=0,
                        deletions=0,
                        diff_preview="\n".join(
                            f"{f.finding_id} [{f.severity}] {f.file}:{f.line} — {f.description}"
                            for f in all_findings_for_remediation
                        ),
                        verified=True,
                    )
                    if sec_decision.decision != "approved":
                        self.event_bus.publish(
                            mission_id,
                            "approval_rejected",
                            "orchestrator",
                            {
                                "approvalId": sec_approval_id,
                                "rejectedBy": "Human Operator",
                                "reason": sec_decision.notes or "Security remediation rejected by operator",
                            },
                        )
                        self.event_bus.publish(
                            mission_id,
                            "mission_escalated",
                            "orchestrator",
                            {
                                "attemptCount": retry_count,
                                "maxAttempts": MAX_RETRIES,
                                "reason": "Security remediation declined by operator",
                                "blockerDetails": sec_decision.notes or "Unresolved security findings require manual review.",
                                "suggestedHumanAction": "Resolve security findings manually or restart mission.",
                            },
                        )
                        return

                    self.event_bus.publish(
                        mission_id,
                        "approval_granted",
                        "orchestrator",
                        {
                            "approvalId": sec_approval_id,
                            "approvedBy": "Human Operator",
                            "notes": sec_decision.notes or "Security patch authorized",
                        },
                    )

                    sec_prompt = "\n".join(
                        f"- {f.finding_id} ({f.severity}) in {f.file}:{f.line}: {f.description} | {f.evidence}"
                        for f in all_findings_for_remediation
                    )
                    target_files_map: dict[str, str] = {}
                    for f in all_findings_for_remediation:
                        try:
                            target_files_map[f.file] = workspace.read_file(f.file)
                        except Exception:
                            pass
                    if not target_files_map:
                        target_files_map = self._select_relevant_files(workspace)

                    sec_edit_plan = await run_samurai(
                        objective=f"Remediate security findings for: {objective}",
                        relevant_files=target_files_map,
                        security_findings=sec_prompt,
                        retry_index=retry_count,
                        budget=budget,
                        llm_config=llm_config,
                        on_budget_update=budget_cb,
                    )
                    unverified_claims.extend(sec_edit_plan.unverified_claims)

                    for edit in sec_edit_plan.edits:
                        self.event_bus.publish(
                            mission_id,
                            "tool_called",
                            "samurai",
                            {
                                "tool": "file_patch",
                                "args": {"path": edit.path},
                                "intent": "Remediate security finding",
                            },
                        )
                        try:
                            msg = workspace.write_file(edit.path, edit.new_content)
                            self.event_bus.publish(
                                mission_id,
                                "tool_result",
                                "samurai",
                                {
                                    "tool": "file_patch",
                                    "output": msg,
                                    "exitCode": 0,
                                    "verified": True,
                                    "affectedFiles": [edit.path],
                                },
                            )
                        except PermissionError as perm_err:
                            self.event_bus.publish(
                                mission_id,
                                "tool_result",
                                "samurai",
                                {
                                    "tool": "file_patch",
                                    "output": f"Blocked unsafe path: {perm_err}",
                                    "exitCode": 1,
                                    "verified": True,
                                },
                            )

                    diff_text, adds, dels, changed_files = workspace.compute_unified_diff()
                    db.update_mission_diff(self.db_path, mission_id, diff_text)
                    db.update_mission_files(self.db_path, mission_id, workspace.snapshot_files_metadata())

                    remaining = await asyncio.to_thread(workspace.scan_secrets)
                    remaining_keys = {(r.file, r.rule) for r in remaining}
                    for old_f in det_findings:
                        if (old_f.file, old_f.rule) not in remaining_keys:
                            self.event_bus.publish(
                                mission_id,
                                "finding_resolved",
                                "shadow",
                                {
                                    "findingId": old_f.finding_id,
                                    "resolution": f"Verified: deterministic scanner confirmed {old_f.rule} removed from {old_f.file}.",
                                    "verified": True,
                                },
                            )

                    if remaining:
                        self.event_bus.publish(
                            mission_id,
                            "mission_escalated",
                            "orchestrator",
                            {
                                "attemptCount": retry_count,
                                "maxAttempts": MAX_RETRIES,
                                "reason": "Unresolved critical security findings",
                                "blockerDetails": "\n".join(f"{r.file}:{r.line} {r.description}" for r in remaining),
                                "suggestedHumanAction": "Remove remaining secrets manually before merging.",
                            },
                        )
                        return

                    self.event_bus.publish(
                        mission_id,
                        "tool_called",
                        "sentinel",
                        {
                            "tool": test_cmd_str,
                            "args": {"phase": "post_security_remediation"},
                            "intent": "Re-verify tests after security patch" if has_test_runner else "Re-verify file syntax after security patch",
                        },
                    )
                    if has_test_runner:
                        retest_res = await asyncio.to_thread(workspace.run_tests)
                        r_passed, r_failed, r_total = parse_test_counts(retest_res.output, retest_res.exit_code)
                        retest_suite = test_cmd_str
                    else:
                        retest_res, r_passed, r_failed, r_total = await asyncio.to_thread(workspace.run_static_verification, changed_files)
                        retest_suite = "Static File & Syntax Verification (post-security)"
                    if retest_res.exit_code != 0:
                        self.event_bus.publish(
                            mission_id,
                            "test_failed",
                            "sentinel",
                            {
                                "suite": retest_suite,
                                "passed": r_passed,
                                "failed": r_failed,
                                "total": r_total,
                                "errorSnippet": retest_res.output.splitlines()[-1] if retest_res.output else "Post-fix verification failed",
                                "output": retest_res.output,
                                "verified": True,
                            },
                        )
                        if retry_count >= MAX_RETRIES:
                            self.event_bus.publish(
                                mission_id,
                                "mission_escalated",
                                "orchestrator",
                                {
                                    "attemptCount": retry_count,
                                    "maxAttempts": MAX_RETRIES,
                                    "reason": "Tests failed after security remediation",
                                    "blockerDetails": retest_res.output[-1500:],
                                    "suggestedHumanAction": "Review post-remediation test failures.",
                                },
                            )
                            return
                        retry_count += 1
                        iterations += 1
                        last_failure_output = retest_res.output
                        self.event_bus.publish(
                            mission_id,
                            "retry",
                            "orchestrator",
                            {
                                "retryIndex": retry_count,
                                "maxRetries": MAX_RETRIES,
                                "routedTo": "samurai",
                                "reason": "Security remediation broke tests",
                                "strategyAdjustment": "Keep secret fix while preserving test behavior.",
                            },
                        )
                        continue

                    self.event_bus.publish(
                        mission_id,
                        "test_passed",
                        "sentinel",
                        {
                            "suite": f"{retest_suite} (post-security)" if has_test_runner else retest_suite,
                            "passed": r_passed,
                            "total": r_total,
                            "durationMs": retest_res.duration_ms,
                            "verified": True,
                            "assertionsCount": r_passed,
                        },
                    )
                    verified_outcomes.append(
                        "Shadow verified: deterministic secret scan clean after remediation"
                    )
                else:
                    verified_outcomes.append("Shadow verified: 0 secrets detected in deterministic scan")

                final_diff_text, final_additions, final_deletions, final_changed_files = workspace.compute_unified_diff()
                db.update_mission_diff(self.db_path, mission_id, final_diff_text)

                # --- Balanced Checkpoint 3: Final Diff Approval Gate ---
                approval_id = f"APP-{approval_round:03d}"
                risk_level = "high" if len(final_changed_files) > 5 else "medium" if len(final_changed_files) > 2 else "low"
                decision = await self._await_approval(
                    mission_id=mission_id,
                    approval_id=approval_id,
                    summary=f"Checkpoint 3 — Apply verified changes across {len(final_changed_files)} file(s). Tests passed and security scan clean.",
                    risk_level=risk_level,
                    files_count=len(final_changed_files),
                    additions=final_additions,
                    deletions=final_deletions,
                    diff_preview=final_diff_text,
                    verified=True,
                )

                if decision.decision == "approved":
                    self.event_bus.publish(
                        mission_id,
                        "approval_granted",
                        "orchestrator",
                        {
                            "approvalId": approval_id,
                            "approvedBy": "Human Operator",
                            "notes": decision.notes or "Approved via DevPilot Mission Control",
                        },
                    )
                    break

                self.event_bus.publish(
                    mission_id,
                    "approval_rejected",
                    "orchestrator",
                    {
                        "approvalId": approval_id,
                        "rejectedBy": "Human Operator",
                        "reason": decision.notes or "Changes rejected by operator",
                    },
                )
                if retry_count >= MAX_RETRIES:
                    self.event_bus.publish(
                        mission_id,
                        "mission_escalated",
                        "orchestrator",
                        {
                            "attemptCount": retry_count,
                            "maxAttempts": MAX_RETRIES,
                            "reason": "Approval rejected after max retry limit",
                            "blockerDetails": decision.notes or "Operator rejected changes.",
                            "suggestedHumanAction": "Start a new mission with updated requirements.",
                        },
                    )
                    return

                retry_count += 1
                iterations += 1
                approval_round += 1
                operator_notes = decision.notes or "Operator rejected previous diff; revise implementation."
                self.event_bus.publish(
                    mission_id,
                    "retry",
                    "orchestrator",
                    {
                        "retryIndex": retry_count,
                        "maxRetries": MAX_RETRIES,
                        "routedTo": "samurai",
                        "reason": "Approval rejected by operator",
                        "strategyAdjustment": operator_notes,
                    },
                )

            verified_outcomes.append(
                f"Tool verified: unified diff across {len(final_changed_files)} file(s) (+{final_additions} / -{final_deletions})"
            )

            # Optional post-approval GitHub branch push & PR creation
            push_summary_note = ""
            if cloned_repo_dir is not None and final_changed_files and parse_github_owner_repo(target_repo_raw):
                if effective_gh_token:
                    self.event_bus.publish(
                        mission_id,
                        "tool_called",
                        "orchestrator",
                        {
                            "tool": "git_push",
                            "args": {"repo": repo_display, "branch": f"devpilot/{mission_id}"},
                            "intent": "Commit verified changes to a new branch and push to GitHub",
                        },
                    )
                    push_res = await asyncio.to_thread(
                        push_changes_to_github,
                        cloned_repo_dir,
                        workspace.workdir,
                        final_changed_files,
                        target_repo_raw,
                        mission_id,
                        title,
                        effective_gh_token,
                    )
                    self.event_bus.publish(
                        mission_id,
                        "tool_result",
                        "orchestrator",
                        {
                            "tool": "git_push",
                            "output": push_res.message,
                            "exitCode": 0 if push_res.success else 1,
                            "verified": True,
                            "affectedFiles": final_changed_files if push_res.success else [],
                        },
                    )
                    if not push_res.success:
                        self.event_bus.publish(
                            mission_id,
                            "mission_escalated",
                            "orchestrator",
                            {
                                "attemptCount": retry_count,
                                "maxAttempts": MAX_RETRIES,
                                "reason": "GitHub push failed after approval",
                                "blockerDetails": push_res.message,
                                "suggestedHumanAction": "Verify your GitHub token has 'Contents: Read & Write' / 'repo' permission for this repository.",
                            },
                        )
                        return
                    verified_outcomes.append(f"GitHub verified: {push_res.message}")
                    push_summary_note = f" {push_res.message}."
                else:
                    self.event_bus.publish(
                        mission_id,
                        "tool_result",
                        "orchestrator",
                        {
                            "tool": "git_push",
                            "output": "Skipped GitHub push: no GITHUB_TOKEN or X-GitHub-Token provided. Verified diff is saved locally in DevPilot.",
                            "exitCode": 0,
                            "verified": True,
                        },
                    )

            duration_ms = int((time.monotonic() - started_at) * 1000)
            self.event_bus.publish(
                mission_id,
                "mission_done",
                "orchestrator",
                {
                    "summary": f"Mission completed: verified changes across {len(final_changed_files)} modified file(s).{push_summary_note}",
                    "verifiedOutcomes": list(dict.fromkeys(verified_outcomes)),
                    "unverifiedClaims": list(dict.fromkeys(c for c in unverified_claims if c)),
                    "durationMs": duration_ms,
                    "tokensUsed": budget.used_tokens,
                    "byok": is_byok,
                    "iterations": iterations,
                },
            )

        except BudgetExhaustedError as exc:
            self.event_bus.publish(
                mission_id,
                "mission_escalated",
                "orchestrator",
                {
                    "attemptCount": retry_count,
                    "maxAttempts": MAX_RETRIES,
                    "reason": "FreeBudget / Token quota exhausted",
                    "blockerDetails": str(exc),
                    "suggestedHumanAction": "Wait for rate-limit window reset or use a Gemini/Groq BYOK key.",
                },
            )
        except LLMConfigError as exc:
            self.event_bus.publish(
                mission_id,
                "mission_escalated",
                "orchestrator",
                {
                    "attemptCount": retry_count,
                    "maxAttempts": MAX_RETRIES,
                    "reason": "LLM configuration missing",
                    "blockerDetails": str(exc),
                    "suggestedHumanAction": "Configure GEMINI_API_KEY / GROQ_API_KEY in backend/.env or provide a BYOK key.",
                },
            )
        except asyncio.CancelledError:
            self.event_bus.publish(
                mission_id,
                "mission_escalated",
                "orchestrator",
                {
                    "attemptCount": retry_count,
                    "maxAttempts": MAX_RETRIES,
                    "reason": "Mission task cancelled",
                    "blockerDetails": "Background orchestration task was cancelled.",
                    "suggestedHumanAction": "Start a new mission to retry.",
                },
            )
            raise
        except (FileNotFoundError, LLMProviderError, Exception) as exc:
            logger.exception("Mission %s failed", mission_id)
            self.event_bus.publish(
                mission_id,
                "mission_escalated",
                "orchestrator",
                {
                    "attemptCount": retry_count,
                    "maxAttempts": MAX_RETRIES,
                    "reason": f"Orchestrator error: {type(exc).__name__}",
                    "blockerDetails": str(exc),
                    "suggestedHumanAction": "Check backend configuration and logs, then start a new mission.",
                },
            )
        finally:
            db.update_mission_tokens_used(self.db_path, mission_id, budget.used_tokens)
            if user_id and not is_byok and reserved_tokens > 0:
                new_balance = db.settle_user_tokens(self.db_path, user_id, mission_id, budget.used_tokens)
                payload = budget.to_event_data()
                payload["walletBalance"] = new_balance
                payload["byok"] = False
                self.event_bus.publish(mission_id, "budget_update", "orchestrator", payload)
            if workspace is not None:
                db.update_mission_files(self.db_path, mission_id, workspace.snapshot_files_metadata())
                workspace.cleanup()
            if cloned_repo_dir is not None:
                shutil.rmtree(cloned_repo_dir.parent, ignore_errors=True)

    async def _run_offline_mock_state_machine(
        self,
        mission_id: str,
        title: str,
        objective: str,
        user_id: Optional[str],
        is_byok: bool,
        llm_config: Optional[RuntimeLLMConfig],
        budget: FreeBudget,
        started_at: float,
    ) -> int:
        """Offline state machine with LLM_PROVIDER=mock (Balanced checkpoints + token escrow)."""
        reserved_tokens = 0
        try:
            if not db.get_mission_diff(self.db_path, mission_id) and SAMPLE_DIFF_PATH.exists():
                db.update_mission_diff(self.db_path, mission_id, SAMPLE_DIFF_PATH.read_text(encoding="utf-8"))

            budget_cb = self._emit_budget_callback(mission_id, user_id, is_byok)
            unverified_claims: list[str] = []

            self.event_bus.publish(
                mission_id,
                "mission_started",
                "orchestrator",
                {
                    "missionId": mission_id,
                    "title": title,
                    "objective": objective,
                    "repo": "acme-corp/billing-service",
                    "branch": "feat/fix-webhook-idempotency",
                    "commit": "7a29e4b",
                    "context": "Offline mock state machine (LLM_PROVIDER=mock, no TARGET_REPO_PATH set)",
                },
            )
            await self._step_delay()

            mock_ctx = ProjectContext(
                language="typescript",
                framework="vitest",
                test_command=["vitest", "run"],
                key_files=["src/api/webhook.ts", "src/config/stripe.ts", "tests/webhook_concurrency.test.ts"],
                readme_excerpt="Mock offline billing service context.",
            )
            plan = await run_shogun(
                title=title,
                objective=objective,
                context=mock_ctx,
                baseline_summary="exit=1, passed=3, failed=1, total=4",
                budget=budget,
                llm_config=llm_config,
                on_budget_update=budget_cb,
            )
            unverified_claims.extend(plan.unverifiedClaims)
            self.event_bus.publish(
                mission_id,
                "plan_created",
                "shogun",
                {
                    "goal": plan.goal,
                    "acceptanceCriteria": plan.acceptanceCriteria,
                    "tasks": [t.model_dump() for t in plan.tasks],
                    "riskAssessment": plan.riskAssessment,
                },
            )
            await self._step_delay()

            # Balanced Checkpoint 1: Plan + Token Reserve Gate
            approved_plan, reserved_tokens = await self._gate_plan_and_reserve_tokens(
                mission_id=mission_id,
                user_id=user_id,
                is_byok=is_byok,
                plan_tasks_count=len(plan.tasks),
                files_count=len(mock_ctx.key_files),
                budget=budget,
            )
            if not approved_plan:
                return reserved_tokens

            # Attempt 1 -> Samurai edit -> Sentinel fails -> Retry 1/3
            edit1 = await run_samurai(
                objective=objective,
                relevant_files={"src/api/webhook.ts": "const seen = new Set();"},
                budget=budget,
                llm_config=llm_config,
                on_budget_update=budget_cb,
            )
            unverified_claims.extend(edit1.unverified_claims)
            self.event_bus.publish(
                mission_id,
                "tool_called",
                "samurai",
                {"tool": "file_write", "args": {"path": "src/api/webhook.ts"}, "intent": "Apply initial fix"},
            )
            self.event_bus.publish(
                mission_id,
                "tool_result",
                "samurai",
                {
                    "tool": "file_write",
                    "output": "src/api/webhook.ts updated with local Map idempotency check.",
                    "exitCode": 0,
                    "verified": True,
                    "affectedFiles": ["src/api/webhook.ts"],
                },
            )
            await self._step_delay()

            self.event_bus.publish(
                mission_id,
                "tool_called",
                "sentinel",
                {"tool": "vitest run", "args": {"suite": "tests/webhook_concurrency.test.ts"}, "intent": "Run concurrency checks"},
            )
            self.event_bus.publish(
                mission_id,
                "test_failed",
                "sentinel",
                {
                    "suite": "tests/webhook_concurrency.test.ts",
                    "passed": 3,
                    "failed": 1,
                    "total": 4,
                    "errorSnippet": "Expected 200, received 500 under parallel duplicate delivery",
                    "output": "FAIL tests/webhook_concurrency.test.ts (3 passed, 1 failed)",
                    "verified": True,
                },
            )
            analysis = await analyze_test_failure(
                test_command="vitest run",
                exit_code=1,
                output="FAIL tests/webhook_concurrency.test.ts",
                budget=budget,
                llm_config=llm_config,
                on_budget_update=budget_cb,
            )
            unverified_claims.extend(analysis.unverified_claims)
            self.event_bus.publish(
                mission_id,
                "retry",
                "orchestrator",
                {
                    "retryIndex": 1,
                    "maxRetries": MAX_RETRIES,
                    "routedTo": "samurai",
                    "reason": "Concurrency test failed (exit 1)",
                    "strategyAdjustment": analysis.suggested_fix_hint,
                },
            )
            await self._step_delay()

            # Attempt 2 -> Samurai fixes -> Sentinel passes
            edit2 = await run_samurai(
                objective=objective,
                relevant_files={"src/api/webhook.ts": "const seen = new Map();"},
                failure_output="RETRY: Race condition under parallel delivery",
                retry_index=1,
                budget=budget,
                llm_config=llm_config,
                on_budget_update=budget_cb,
            )
            unverified_claims.extend(edit2.unverified_claims)
            self.event_bus.publish(
                mission_id,
                "tool_called",
                "samurai",
                {"tool": "file_write", "args": {"path": "src/api/webhook.ts"}, "intent": "Use atomic distributed lock"},
            )
            self.event_bus.publish(
                mission_id,
                "tool_result",
                "samurai",
                {
                    "tool": "file_write",
                    "output": "src/api/webhook.ts updated with atomic Redis SETNX lock.",
                    "exitCode": 0,
                    "verified": True,
                    "affectedFiles": ["src/api/webhook.ts"],
                },
            )
            self.event_bus.publish(
                mission_id,
                "test_passed",
                "sentinel",
                {
                    "suite": "tests/webhook_concurrency.test.ts",
                    "passed": 4,
                    "total": 4,
                    "durationMs": 380,
                    "verified": True,
                    "assertionsCount": 16,
                },
            )
            await self._step_delay()

            # Shadow finding -> Balanced Checkpoint 2 (Security Gate) -> Samurai fix -> Shadow resolved
            review = await run_shadow_review(
                diff_text=db.get_mission_diff(self.db_path, mission_id),
                deterministic_findings_summary="SEC-0842 CRITICAL src/config/stripe.ts:14 Hardcoded secret",
                budget=budget,
                llm_config=llm_config,
                on_budget_update=budget_cb,
            )
            unverified_claims.extend(review.unverified_claims)
            self.event_bus.publish(
                mission_id,
                "review_finding",
                "shadow",
                {
                    "findingId": "SEC-0842",
                    "severity": "critical",
                    "category": "security",
                    "file": "src/config/stripe.ts",
                    "line": 14,
                    "rule": "CWE-798: Hardcoded Credentials",
                    "description": "Hardcoded Stripe webhook signing secret fallback detected.",
                    "evidence": "process.env.STRIPE_WEBHOOK_SECRET || 'whsec_...'",
                    "remediationTarget": "samurai",
                },
            )
            await self._step_delay()

            sec_decision = await self._await_approval(
                mission_id=mission_id,
                approval_id="SEC-GATE-001",
                summary="Checkpoint 2 — Shadow flagged SEC-0842 (critical). Approve Samurai security patch?",
                risk_level="high",
                files_count=1,
                additions=0,
                deletions=0,
                diff_preview="SEC-0842 [critical] src/config/stripe.ts:14 — Hardcoded Stripe webhook signing secret",
                verified=True,
            )
            if sec_decision.decision != "approved":
                self.event_bus.publish(
                    mission_id,
                    "approval_rejected",
                    "orchestrator",
                    {
                        "approvalId": "SEC-GATE-001",
                        "rejectedBy": "Human Operator",
                        "reason": sec_decision.notes or "Security patch rejected",
                    },
                )
                self.event_bus.publish(
                    mission_id,
                    "mission_escalated",
                    "orchestrator",
                    {
                        "attemptCount": 1,
                        "maxAttempts": MAX_RETRIES,
                        "reason": "Security remediation declined by operator",
                        "blockerDetails": sec_decision.notes or "SEC-0842 unresolved.",
                        "suggestedHumanAction": "Patch src/config/stripe.ts manually.",
                    },
                )
                return reserved_tokens

            self.event_bus.publish(
                mission_id,
                "approval_granted",
                "orchestrator",
                {
                    "approvalId": "SEC-GATE-001",
                    "approvedBy": "Human Operator",
                    "notes": sec_decision.notes or "Security remediation authorized",
                },
            )

            sec_fix = await run_samurai(
                objective="Remove hardcoded secret",
                relevant_files={"src/config/stripe.ts": "const SECRET = 'whsec_test_1234567890';"},
                security_findings="SEC-0842 CWE-798",
                budget=budget,
                llm_config=llm_config,
                on_budget_update=budget_cb,
            )
            unverified_claims.extend(sec_fix.unverified_claims)
            self.event_bus.publish(
                mission_id,
                "tool_called",
                "samurai",
                {"tool": "file_patch", "args": {"path": "src/config/stripe.ts"}, "intent": "Enforce env var for secret"},
            )
            self.event_bus.publish(
                mission_id,
                "tool_result",
                "samurai",
                {
                    "tool": "file_patch",
                    "output": "src/config/stripe.ts updated: hardcoded secret removed.",
                    "exitCode": 0,
                    "verified": True,
                    "affectedFiles": ["src/config/stripe.ts"],
                },
            )
            self.event_bus.publish(
                mission_id,
                "finding_resolved",
                "shadow",
                {
                    "findingId": "SEC-0842",
                    "resolution": "Verified: secret scanner confirms hardcoded secret removed.",
                    "verified": True,
                },
            )
            await self._step_delay()

            # Balanced Checkpoint 3: Final Approval Gate
            approval_round = 1
            while True:
                approval_id = f"APP-{approval_round:03d}"
                decision = await self._await_approval(
                    mission_id=mission_id,
                    approval_id=approval_id,
                    summary="Checkpoint 3 — All checks passed and SEC-0842 resolved. Ready for human sign-off.",
                    risk_level="low",
                    files_count=2,
                    additions=42,
                    deletions=11,
                    diff_preview=db.get_mission_diff(self.db_path, mission_id),
                    verified=True,
                )
                if decision.decision == "approved":
                    self.event_bus.publish(
                        mission_id,
                        "approval_granted",
                        "orchestrator",
                        {
                            "approvalId": approval_id,
                            "approvedBy": "Human Operator",
                            "notes": decision.notes or "Approved via DevPilot Mission Control",
                        },
                    )
                    break
                self.event_bus.publish(
                    mission_id,
                    "approval_rejected",
                    "orchestrator",
                    {
                        "approvalId": approval_id,
                        "rejectedBy": "Human Operator",
                        "reason": decision.notes or "Rejected by operator",
                    },
                )
                approval_round += 1
                self.event_bus.publish(
                    mission_id,
                    "retry",
                    "orchestrator",
                    {
                        "retryIndex": min(approval_round - 1, MAX_RETRIES),
                        "maxRetries": MAX_RETRIES,
                        "routedTo": "samurai",
                        "reason": "Approval rejected by operator",
                        "strategyAdjustment": decision.notes or "Apply requested revision",
                    },
                )
                await self._step_delay()

            duration_ms = int((time.monotonic() - started_at) * 1000)
            self.event_bus.publish(
                mission_id,
                "mission_done",
                "orchestrator",
                {
                    "summary": "Mission accomplished: tests verified, SEC-0842 resolved, operator sign-off recorded.",
                    "verifiedOutcomes": [
                        "Sentinel verified: 4/4 concurrency tests passed (exit 0)",
                        "Shadow verified: SEC-0842 resolved; 0 hardcoded secrets remain",
                        "Tool verified: unified diff ready (+42 / -11 across 2 files)",
                    ],
                    "unverifiedClaims": list(dict.fromkeys(c for c in unverified_claims if c)),
                    "durationMs": duration_ms,
                    "tokensUsed": budget.used_tokens,
                    "byok": is_byok,
                    "iterations": 2,
                },
            )
            return reserved_tokens

        except BudgetExhaustedError as exc:
            self.event_bus.publish(
                mission_id,
                "mission_escalated",
                "orchestrator",
                {
                    "attemptCount": 1,
                    "maxAttempts": MAX_RETRIES,
                    "reason": "FreeBudget / Token quota exhausted",
                    "blockerDetails": str(exc),
                    "suggestedHumanAction": "Adjust FreeBudget limits or supply a Gemini/Groq BYOK key.",
                },
            )
            return reserved_tokens

    def submit_approval(self, mission_id: str, payload: ApprovalRequest) -> bool:
        pending = self._approval_futures.get(mission_id, {})
        fut = pending.pop(payload.approvalId, None)
        if fut and not fut.done():
            fut.set_result(payload)
            return True

        if payload.decision == "approved":
            self.event_bus.publish(
                mission_id,
                "approval_granted",
                "orchestrator",
                {
                    "approvalId": payload.approvalId,
                    "approvedBy": "Human Operator",
                    "notes": payload.notes or "Approved via DevPilot Mission Control",
                },
            )
        else:
            self.event_bus.publish(
                mission_id,
                "approval_rejected",
                "orchestrator",
                {
                    "approvalId": payload.approvalId,
                    "rejectedBy": "Human Operator",
                    "reason": payload.notes or "Rejected via DevPilot Mission Control",
                },
            )
        return False

    def submit_clarification(self, mission_id: str, question_id: str, answer: str) -> None:
        pending = self._clarification_futures.get(mission_id, {})
        fut = pending.pop(question_id, None)
        if fut and not fut.done():
            fut.set_result(answer)

        self.event_bus.publish(
            mission_id,
            "tool_result",
            "shogun",
            {
                "tool": "human_clarification",
                "output": f'Operator answered ({question_id}): "{answer}"',
                "exitCode": 0,
                "verified": True,
            },
        )

    def submit_instruction(self, mission_id: str, instruction: str) -> None:
        self._instructions.setdefault(mission_id, []).append(instruction)
        self.event_bus.publish(
            mission_id,
            "tool_result",
            "orchestrator",
            {
                "tool": "operator_directive",
                "output": f"Operator directive queued for next step: {instruction}",
                "exitCode": 0,
                "verified": True,
            },
        )

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
