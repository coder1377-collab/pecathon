from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Callable, Optional


class BudgetExhaustedError(RuntimeError):
    """Raised when FreeBudget call/token limits or rate-limit retries are exhausted."""


AGENT_BUDGET_SHARES: dict[str, float] = {
    "shogun": 0.10,
    "samurai": 0.50,
    "sentinel": 0.10,
    "shadow": 0.15,
    "reserve": 0.15,
}


class FreeBudget:
    """Free-tier call, token, and RPM rate limiter for multi-agent LLM orchestration."""

    def __init__(
        self,
        max_calls: int = 40,
        max_tokens: int = 150_000,
        rpm: int = 10,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Optional[Callable[[float], object]] = None,
        backoff_base_seconds: float = 1.0,
    ) -> None:
        self.max_calls = max_calls
        self.max_tokens = max_tokens
        self.rpm = rpm
        self.window_seconds = window_seconds
        self._clock = clock
        self._sleep = sleep_fn or asyncio.sleep
        self.backoff_base_seconds = backoff_base_seconds

        self.calls = 0
        self.used_tokens = 0
        self.agent_tokens: dict[str, int] = {k: 0 for k in AGENT_BUDGET_SHARES}
        self._timestamps: deque[float] = deque()

    def exhausted(self) -> bool:
        return self.calls >= self.max_calls or self.used_tokens >= self.max_tokens

    def warning(self) -> bool:
        return (
            self.calls >= int(0.8 * self.max_calls)
            or self.used_tokens >= int(0.8 * self.max_tokens)
        )

    def exhaustion_reason(self) -> str:
        if self.calls >= self.max_calls:
            return f"FreeBudget call limit reached ({self.calls}/{self.max_calls} calls)"
        if self.used_tokens >= self.max_tokens:
            return f"FreeBudget token limit reached ({self.used_tokens}/{self.max_tokens} tokens)"
        return "FreeBudget exhausted"

    async def wait_turn(self) -> None:
        """Sliding 60s window RPM limiter; sleeps if rpm would be exceeded."""
        if self.exhausted():
            raise BudgetExhaustedError(self.exhaustion_reason())

        if self.rpm <= 0:
            return

        while True:
            now = self._clock()
            cutoff = now - self.window_seconds
            while self._timestamps and self._timestamps[0] <= cutoff:
                self._timestamps.popleft()

            if len(self._timestamps) < self.rpm:
                self._timestamps.append(now)
                return

            wait_for = max(0.01, (self._timestamps[0] + self.window_seconds) - now)
            res = self._sleep(wait_for)
            if asyncio.iscoroutine(res):
                await res

    def record_usage(self, tokens: int, agent: Optional[str] = None) -> None:
        self.calls += 1
        safe_tokens = max(0, int(tokens))
        self.used_tokens += safe_tokens
        if agent:
            key = agent if agent in self.agent_tokens else "reserve"
            self.agent_tokens[key] += safe_tokens

    def to_event_data(self) -> dict[str, object]:
        return {
            "used": self.used_tokens,
            "total": self.max_tokens,
            "calls": self.calls,
            "maxCalls": self.max_calls,
            "warning": self.warning(),
        }
