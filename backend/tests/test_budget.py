from __future__ import annotations

import pytest

from app.budget import BudgetExhaustedError, FreeBudget
from app.llm.base import RateLimitError, call_llm


def test_budget_limits_and_warning():
    budget = FreeBudget(max_calls=10, max_tokens=1000, rpm=10)
    assert not budget.exhausted()
    assert not budget.warning()

    for _ in range(7):
        budget.record_usage(50, agent="samurai")
    assert not budget.warning()

    budget.record_usage(50, agent="samurai")  # 8/10 calls = 80%
    assert budget.warning()
    assert not budget.exhausted()

    budget.record_usage(100, agent="shogun")
    budget.record_usage(100, agent="shadow")  # 10/10 calls
    assert budget.exhausted()
    assert budget.to_event_data()["calls"] == 10


def test_budget_token_exhaustion():
    budget = FreeBudget(max_calls=40, max_tokens=500, rpm=10)
    budget.record_usage(400, agent="samurai")
    assert budget.warning()
    assert not budget.exhausted()

    budget.record_usage(100, agent="samurai")
    assert budget.exhausted()
    assert "token limit" in budget.exhaustion_reason().lower()


@pytest.mark.asyncio
async def test_budget_rpm_sliding_window_sleeps():
    now = 0.0
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    budget = FreeBudget(
        max_calls=20,
        max_tokens=100_000,
        rpm=3,
        window_seconds=60.0,
        clock=fake_clock,
        sleep_fn=fake_sleep,
    )

    await budget.wait_turn()
    now += 1.0
    await budget.wait_turn()
    now += 1.0
    await budget.wait_turn()
    assert sleeps == []

    # 4th call within 60s window must sleep until first timestamp exits window
    await budget.wait_turn()
    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(58.0, abs=0.05)


@pytest.mark.asyncio
async def test_rate_limit_backoff_and_escalation(monkeypatch):
    import app.llm.gemini as gemini_mod

    attempts = 0

    async def always_429(**kwargs):
        nonlocal attempts
        attempts += 1
        raise RateLimitError("429 RESOURCE_EXHAUSTED")

    monkeypatch.setattr(gemini_mod, "generate_gemini", always_429)

    budget = FreeBudget(max_calls=10, max_tokens=10_000, rpm=10, backoff_base_seconds=0.01)
    with pytest.raises(BudgetExhaustedError, match="429"):
        await call_llm(
            system_prompt="sys",
            user_prompt="usr",
            agent="samurai",
            budget=budget,
            provider_override="gemini",
        )
    assert attempts == 3
