"""Free-tier protection: rate limiter, small plans, early stagnation escalation."""

from __future__ import annotations

import asyncio

import pytest

import core.rate_limiter as rl
from agents.planner_agent import is_boilerplate_task
from core.rate_limiter import QuotaExhaustedError, RateLimiter, estimate_tokens


class FakeClock:
    """Deterministic time: asyncio.sleep advances the clock instantly."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept = 0.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds


@pytest.fixture()
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(rl.time, "monotonic", c.monotonic)
    monkeypatch.setattr(rl.asyncio, "sleep", c.sleep)
    return c


def _limiter(**limits) -> RateLimiter:
    lim = RateLimiter()
    lim._seeded = True  # no DB in these unit tests
    lim.configure({"llm": {"rate_limits": {
        "safety_factor": 1.0, "prefer_wait_seconds": 5,
        "default": {"tpm": 8000, "rpm": 30, "rpd": 1000, "tpd": 200000},
        "models": {m: v for m, v in limits.items()}}}})
    return lim


def test_waits_when_minute_budget_full(clock) -> None:
    lim = _limiter(a={"tpm": 1000})
    asyncio.run(lim.acquire(["a"], 800))
    t = asyncio.run(lim.acquire(["a"], 400))           # 800 + 400 > 1000 → must wait for expiry
    assert t.model == "a" and 59 <= clock.slept <= 66


def test_settle_frees_overestimated_budget(clock) -> None:
    lim = _limiter(a={"tpm": 1000})
    ticket = asyncio.run(lim.acquire(["a"], 900))        # reserved prompt + max_tokens
    lim.settle(ticket, 200)                               # real usage was much lower
    asyncio.run(lim.acquire(["a"], 700))
    assert clock.slept == 0


def test_falls_back_to_model_with_free_quota(clock) -> None:
    lim = _limiter(a={"tpm": 1000}, b={"tpm": 1000})
    asyncio.run(lim.acquire(["a"], 900))
    t = asyncio.run(lim.acquire(["a", "b"], 500))       # a would need ~60 s, b is free now
    assert t.model == "b" and clock.slept == 0


def test_rpm_limit(clock) -> None:
    lim = _limiter(a={"tpm": 10**6, "rpm": 2})
    for _ in range(2):
        asyncio.run(lim.acquire(["a"], 1))
    asyncio.run(lim.acquire(["a"], 1))
    assert clock.slept >= 59


def test_daily_quota_fails_fast(clock) -> None:
    lim = _limiter(a={"rpd": 2})
    asyncio.run(lim.acquire(["a"], 10))
    asyncio.run(lim.acquire(["a"], 10))
    with pytest.raises(QuotaExhaustedError):
        asyncio.run(lim.acquire(["a"], 10))


def test_429_blocks_for_requested_time(clock) -> None:
    lim = _limiter(a={})
    wait = lim.penalize("a", "Rate limit reached ... Please try again in 10.11s. Need more tokens?")
    assert 10 <= wait <= 11.5
    asyncio.run(lim.acquire(["a"], 10))
    assert clock.slept >= 10


def test_fit_max_tokens_never_exceeds_minute_budget() -> None:
    lim = _limiter(a={"tpm": 8000})
    assert lim.fit_max_tokens("a", prompt_tokens=6000, max_tokens=3000) == 2000
    assert lim.fit_max_tokens("a", prompt_tokens=100, max_tokens=3000) == 3000


def test_estimate_tokens_is_conservative() -> None:
    assert estimate_tokens("x" * 3200) >= 1000


@pytest.mark.parametrize("files,expected", [
    (["LICENSE"], True), (["README.md"], True), (["pyproject.toml", "setup.cfg"], True),
    (["app/ledger.py"], False), (["app/ledger.py", "README.md"], False),
])
def test_planner_drops_boilerplate_tasks(files, expected) -> None:
    assert is_boilerplate_task({"files": files}) is expected
