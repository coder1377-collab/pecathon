from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from app import db
from app.event_bus import EventBus
from app.llm.base import RuntimeLLMConfig, call_llm
from app.models import ApprovalRequest
from app.orchestrator import MissionOrchestrator


@pytest.mark.asyncio
async def test_offline_mock_full_state_machine_and_wallet_escrow(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("TARGET_REPO_PATH", "")
    monkeypatch.setenv("MOCK_EVENT_DELAY_SECONDS", "0")

    db_path = str(tmp_path / "mock.db")
    db.init_db(db_path)
    user = db.create_user(db_path, "bob@example.com", "password123", name="Bob")
    bus = EventBus(db_path)
    orch = MissionOrchestrator(db_path, bus)

    db.create_mission(db_path, "mission_001", "Offline Mock", "Verify state machine", user_id=user.id)
    _, queue = bus.subscribe("mission_001", after_seq=0)
    orch.start_mission("mission_001", "Offline Mock", "Verify state machine", user_id=user.id)

    seen_types: list[str] = []
    approval_ids: list[str] = []
    while True:
        ev = await asyncio.wait_for(queue.get(), timeout=5.0)
        seen_types.append(ev.type)
        if ev.type == "approval_requested":
            approval_ids.append(ev.data["approvalId"])
            orch.submit_approval(
                "mission_001",
                ApprovalRequest(approvalId=ev.data["approvalId"], decision="approved", notes="Verified"),
            )
        if ev.type == "mission_done":
            assert len(ev.data["verifiedOutcomes"]) > 0
            assert len(ev.data["unverifiedClaims"]) > 0
            assert ev.data["tokensUsed"] > 0
            break

    # Balanced checkpoints: Plan + Security + Final Diff
    assert approval_ids == ["PLAN-001", "SEC-GATE-001", "APP-001"]
    for expected in ("mission_started", "plan_created", "test_failed", "retry", "test_passed", "review_finding", "finding_resolved", "budget_update", "approval_requested", "approval_granted", "mission_done"):
        assert expected in seen_types

    updated_user = db.get_user_by_id(db_path, user.id)
    assert updated_user is not None
    assert updated_user.tokenBalance == user.tokenLimit - ev.data["tokensUsed"]

    await orch.shutdown()


@pytest.mark.asyncio
async def test_real_temp_repo_red_to_green_with_mock_llm(tmp_path: Path, monkeypatch):
    repo = tmp_path / "target_repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("TARGET_REPO_PATH", str(repo))
    monkeypatch.setenv("TEST_COMMAND", f"{sys.executable} -m pytest -q")
    monkeypatch.setenv("MOCK_EVENT_DELAY_SECONDS", "0")

    db_path = str(tmp_path / "real_repo.db")
    db.init_db(db_path)
    bus = EventBus(db_path)
    orch = MissionOrchestrator(db_path, bus)

    db.create_mission(db_path, "mission_001", "Fix add()", "Make test_add pass")
    _, queue = bus.subscribe("mission_001", after_seq=0)
    orch.start_mission("mission_001", "Fix add()", "Make test_add pass")

    seen_types: list[str] = []
    rejected_final_once = False
    while True:
        ev = await asyncio.wait_for(queue.get(), timeout=10.0)
        seen_types.append(ev.type)
        if ev.type == "approval_requested":
            app_id = ev.data["approvalId"]
            if app_id.startswith("APP-") and not rejected_final_once:
                rejected_final_once = True
                orch.submit_approval(
                    "mission_001",
                    ApprovalRequest(approvalId=app_id, decision="rejected", notes="Check diff once more"),
                )
            else:
                orch.submit_approval(
                    "mission_001",
                    ApprovalRequest(approvalId=app_id, decision="approved", notes="LGTM"),
                )
        if ev.type == "mission_done":
            assert any("Sentinel verified:" in item for item in ev.data["verifiedOutcomes"])
            break

    assert "test_failed" in seen_types
    assert "retry" in seen_types
    assert "test_passed" in seen_types
    assert "approval_rejected" in seen_types
    assert "approval_granted" in seen_types
    assert "diff --git a/calc.py b/calc.py" in db.get_mission_diff(db_path, "mission_001")
    assert "return a - b" in (repo / "calc.py").read_text(encoding="utf-8")

    await orch.shutdown()


@pytest.mark.asyncio
async def test_escalates_after_three_failed_retries(tmp_path: Path, monkeypatch):
    repo = tmp_path / "broken_repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def always_broken():\n    return False\n", encoding="utf-8")
    (repo / "test_calc.py").write_text(
        "from calc import always_broken\n\ndef test_broken():\n    assert always_broken() is True\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("TARGET_REPO_PATH", str(repo))
    monkeypatch.setenv("TEST_COMMAND", f"{sys.executable} -m pytest -q")
    monkeypatch.setenv("MOCK_EVENT_DELAY_SECONDS", "0")

    db_path = str(tmp_path / "escalate.db")
    db.init_db(db_path)
    bus = EventBus(db_path)
    orch = MissionOrchestrator(db_path, bus)

    db.create_mission(db_path, "mission_001", "Unfixable", "Should escalate after 3 retries")
    _, queue = bus.subscribe("mission_001", after_seq=0)
    orch.start_mission("mission_001", "Unfixable", "Should escalate after 3 retries")

    retries = 0
    while True:
        ev = await asyncio.wait_for(queue.get(), timeout=10.0)
        if ev.type == "approval_requested":
            orch.submit_approval(
                "mission_001",
                ApprovalRequest(approvalId=ev.data["approvalId"], decision="approved"),
            )
        if ev.type == "retry":
            retries += 1
        if ev.type == "mission_escalated":
            assert retries == 3
            assert ev.data["attemptCount"] == 3
            break

    await orch.shutdown()


@pytest.mark.asyncio
async def test_groq_provider_and_gemini_fallback(monkeypatch):
    import app.llm.gemini as gemini_mod
    import app.llm.groq as groq_mod
    from app.llm.base import LLMResponse, RateLimitError

    async def gemini_rate_limit(**kwargs):
        raise RateLimitError("429 quota exceeded")

    async def groq_ok(**kwargs):
        return LLMResponse(text='{"ok": true}', usage_tokens=42, provider="groq", model="test-groq-model")

    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    monkeypatch.setenv("GEMINI_MODEL", "g-model")
    monkeypatch.setenv("GROQ_API_KEY", "q-key")
    monkeypatch.setenv("GROQ_MODEL", "q-model")
    monkeypatch.setattr(gemini_mod, "generate_gemini", gemini_rate_limit)
    monkeypatch.setattr(groq_mod, "generate_groq", groq_ok)

    # Server-key fallback: gemini -> groq
    resp = await call_llm(
        system_prompt="sys",
        user_prompt="usr",
        agent="shogun",
        llm_config=RuntimeLLMConfig(provider="gemini"),
    )
    assert resp.provider == "groq"
    assert resp.usage_tokens == 42


@pytest.mark.asyncio
async def test_repo_without_test_runner_creates_index_html(tmp_path: Path, monkeypatch):
    repo = tmp_path / "static_demo_repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Demo Repo\n", encoding="utf-8")

    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("TARGET_REPO_PATH", str(repo))
    monkeypatch.delenv("TEST_COMMAND", raising=False)
    monkeypatch.setenv("MOCK_EVENT_DELAY_SECONDS", "0")

    db_path = str(tmp_path / "static_demo.db")
    db.init_db(db_path)
    bus = EventBus(db_path)
    orch = MissionOrchestrator(db_path, bus)

    db.create_mission(db_path, "mission_001", "Add index.html", "Create an index.html file in this repo")
    _, queue = bus.subscribe("mission_001", after_seq=0)
    orch.start_mission("mission_001", "Add index.html", "Create an index.html file in this repo")

    seen_types: list[str] = []
    while True:
        ev = await asyncio.wait_for(queue.get(), timeout=10.0)
        seen_types.append(ev.type)
        if ev.type == "approval_requested":
            orch.submit_approval(
                "mission_001",
                ApprovalRequest(approvalId=ev.data["approvalId"], decision="approved", notes="Looks good"),
            )
        if ev.type == "mission_done":
            assert any("file & syntax checks passed" in item for item in ev.data["verifiedOutcomes"])
            break

    assert "test_passed" in seen_types
    assert "diff --git a/index.html b/index.html" in db.get_mission_diff(db_path, "mission_001")
    files_meta = db.get_mission_files(db_path, "mission_001")
    index_entry = next(f for f in files_meta if f["path"] == "index.html")
    assert index_entry["status"] == "created"
    assert "<h1>" in index_entry["content"]
    await orch.shutdown()
