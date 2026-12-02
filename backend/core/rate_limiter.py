"""
Client-side rate limiter — keeps the framework inside Groq's free tier.

Measured limits for the free tier (per **organisation**, per **model**; all
API keys of one account share them — rotating keys does not help):

=====================  =====  =====  =======  =========
model                  TPM    RPM    RPD      TPD
=====================  =====  =====  =======  =========
openai/gpt-oss-120b    8 000  30     1 000    200 000
openai/gpt-oss-20b     8 000  30     1 000    200 000
=====================  =====  =====  =======  =========

Strategy
--------
1. **Reserve before calling.** Each call reserves ``prompt_estimate +
   max_tokens`` in a 60-second sliding window per model and waits until the
   reservation fits under ``safety × TPM`` (and RPM). After the call the
   reservation is corrected to the real usage.
2. **Spread across buckets.** Each model has its own quota, so an agent may
   list fallback models; when the primary would make us wait longer than
   ``prefer_wait_seconds`` the call goes to the model that is free soonest.
3. **Daily budget from the database.** Requests / tokens used in the last
   24 h are read from ``llm_calls`` at start-up, so the daily cap survives
   restarts. When every candidate model is out of daily quota the run fails
   fast with a clear message instead of hammering the API.
4. **429 feedback.** A rate-limit error blocks that model for the
   ``try again in Xs`` the API asked for.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

WINDOW_S = 60.0
DAY_S = 86_400.0
CHARS_PER_TOKEN = 3.2  # conservative estimate for code-heavy JSON prompts


class QuotaExhaustedError(RuntimeError):
    """Every candidate model is out of daily quota — retrying today is pointless."""


def estimate_tokens(*texts: str) -> int:
    """Cheap, conservative token estimate (no tokenizer dependency)."""
    return int(sum(len(t or "") for t in texts) / CHARS_PER_TOKEN) + 16


@dataclass
class _Reservation:
    ts: float
    tokens: int


@dataclass
class _Bucket:
    tpm: int
    rpm: int
    rpd: int
    tpd: int
    window: deque = field(default_factory=deque)       # _Reservation within 60 s
    blocked_until: float = 0.0
    day_requests: int = 0
    day_tokens: int = 0

    def _purge(self, now: float) -> None:
        while self.window and now - self.window[0].ts >= WINDOW_S:
            self.window.popleft()

    def wait_for(self, tokens: int, now: float, safety: float) -> float:
        """Seconds until a reservation of ``tokens`` fits (0 = now)."""
        self._purge(now)
        wait = max(0.0, self.blocked_until - now)
        budget = int(self.tpm * safety)
        used = sum(r.tokens for r in self.window)
        if used + tokens > budget:
            freed = used
            for r in self.window:  # oldest first: when does enough expire?
                freed -= r.tokens
                if freed + tokens <= budget:
                    wait = max(wait, r.ts + WINDOW_S - now)
                    break
            else:
                wait = max(wait, WINDOW_S)
        if len(self.window) >= max(1, int(self.rpm * safety)):
            wait = max(wait, self.window[0].ts + WINDOW_S - now)
        return wait

    def daily_left(self, tokens: int) -> bool:
        return self.day_requests < self.rpd and self.day_tokens + tokens <= self.tpd


@dataclass
class Ticket:
    """A reservation handed to the caller; settle it with the real usage."""

    model: str
    reservation: _Reservation
    waited_s: float


class RateLimiter:
    """Process-wide limiter shared by every agent."""

    def __init__(self) -> None:
        self._buckets: dict[str, _Bucket] = {}
        self._lock = asyncio.Lock()
        self.safety = 0.85
        self.prefer_wait_s = 8.0
        self._limits: dict[str, dict[str, int]] = {}
        self._defaults = {"tpm": 8000, "rpm": 30, "rpd": 1000, "tpd": 200_000}
        self._seeded = False

    # ------------------------------------------------------------------ config
    def configure(self, config: dict[str, Any]) -> None:
        """(Re)load limits from ``config.llm.rate_limits``."""
        rl = ((config.get("llm") or {}).get("rate_limits") or {})
        self.safety = float(rl.get("safety_factor", 0.85))
        self.prefer_wait_s = float(rl.get("prefer_wait_seconds", 8.0))
        self._defaults = {k: int(rl.get("default", {}).get(k, v)) for k, v in self._defaults.items()}
        self._limits = {m: {k: int(v) for k, v in lim.items()} for m, lim in (rl.get("models") or {}).items()}
        for model, bucket in self._buckets.items():
            lim = self._limit(model)
            bucket.tpm, bucket.rpm, bucket.rpd, bucket.tpd = lim["tpm"], lim["rpm"], lim["rpd"], lim["tpd"]

    def _limit(self, model: str) -> dict[str, int]:
        key = model.split("/", 1)[1] if model.startswith("groq/") else model
        return {**self._defaults, **self._limits.get(key, {})}

    def _bucket(self, model: str) -> _Bucket:
        if model not in self._buckets:
            lim = self._limit(model)
            self._buckets[model] = _Bucket(lim["tpm"], lim["rpm"], lim["rpd"], lim["tpd"])
        return self._buckets[model]

    def _seed_daily_usage(self) -> None:
        """Load last-24h usage per model from the llm_calls table (once)."""
        if self._seeded:
            return
        self._seeded = True
        try:
            from datetime import datetime, timedelta, timezone

            from sqlalchemy import func, select

            from db.engine import get_engine
            from db.models import LLMCallRow

            since = datetime.now(timezone.utc) - timedelta(seconds=DAY_S)
            with get_engine().connect() as conn:
                rows = conn.execute(
                    select(LLMCallRow.model, func.count(),
                           func.sum(LLMCallRow.prompt_tokens + LLMCallRow.completion_tokens))
                    .where(LLMCallRow.ts >= since).group_by(LLMCallRow.model)).all()
            for model, calls, tokens in rows:
                if model:
                    b = self._bucket(model)
                    b.day_requests += int(calls or 0)
                    b.day_tokens += int(tokens or 0)
        except Exception:  # noqa: BLE001 — limiter must work without a DB
            pass

    # ------------------------------------------------------------------ api
    def budget(self, model: str) -> int:
        """Usable tokens per minute for one model (TPM × safety factor)."""
        return int(self._bucket(model).tpm * self.safety)

    def fit_max_tokens(self, model: str, prompt_tokens: int, max_tokens: int, floor: int = 600) -> int:
        """Shrink max_tokens so a single request can ever fit in one minute's budget."""
        return max(floor, min(max_tokens, self.budget(model) - prompt_tokens))

    async def acquire(self, models: list[str], tokens: int) -> Ticket:
        """
        Wait for capacity and reserve it on the best candidate model.

        Args:
            models (list[str]): Primary model first, then fallbacks.
            tokens (int): Tokens to reserve (prompt estimate + max_tokens).

        Returns:
            Ticket: The chosen model + reservation.

        Raises:
            QuotaExhaustedError: Every candidate is out of daily quota.
        """
        self._seed_daily_usage()
        started = time.monotonic()
        while True:
            async with self._lock:
                now = time.monotonic()
                options = []
                for i, m in enumerate(models):
                    b = self._bucket(m)
                    if not b.daily_left(tokens):
                        continue
                    options.append((b.wait_for(tokens, now, self.safety), i, m))
                if not options:
                    raise QuotaExhaustedError(
                        f"daily free-tier quota exhausted for {', '.join(models)} "
                        "(1000 requests or 200k tokens per model per day) — try again tomorrow "
                        "or add another model to fallback_models")
                primary = next((o for o in options if o[1] == 0), None)
                choice = primary if primary and primary[0] <= self.prefer_wait_s else min(options)
                wait, _, model = choice
                if wait <= 0:
                    b = self._bucket(model)
                    res = _Reservation(now, tokens)
                    b.window.append(res)
                    b.day_requests += 1
                    b.day_tokens += tokens
                    return Ticket(model, res, time.monotonic() - started)
            await asyncio.sleep(min(wait, 5.0) + 0.05)

    def settle(self, ticket: Ticket, actual_tokens: int | None) -> None:
        """Replace the reservation with the real usage (None keeps the estimate)."""
        if actual_tokens is None:
            return
        b = self._bucket(ticket.model)
        b.day_tokens += int(actual_tokens) - ticket.reservation.tokens
        ticket.reservation.tokens = int(actual_tokens)

    def penalize(self, model: str, error_text: str) -> float:
        """Block a model after a 429 for as long as the API asked."""
        m = re.search(r"try again in (?:(\d+)m)?([\d.]+)\s*s", error_text)
        wait = (int(m.group(1) or 0) * 60 + float(m.group(2)) + 0.5) if m else 10.0
        b = self._bucket(model)
        b.blocked_until = max(b.blocked_until, time.monotonic() + wait)
        if "per day" in error_text.lower() or "(rpd)" in error_text.lower() or "(tpd)" in error_text.lower():
            b.day_requests = b.rpd  # daily cap hit: stop using this model today
        return wait

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """Current usage per model (for logs / dashboard)."""
        now = time.monotonic()
        out = {}
        for m, b in self._buckets.items():
            b._purge(now)
            out[m] = {"tokens_last_minute": sum(r.tokens for r in b.window), "tpm": b.tpm,
                      "requests_last_minute": len(b.window), "requests_today": b.day_requests,
                      "rpd": b.rpd, "tokens_today": b.day_tokens, "tpd": b.tpd}
        return out


limiter = RateLimiter()
