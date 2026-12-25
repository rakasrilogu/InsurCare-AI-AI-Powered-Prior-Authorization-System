"""
InsurCare AI — Token Bucket Rate Limiter for LLM API Calls
===========================================================
Prevents exceeding the LLM provider's requests-per-second (RPS) quota when
multiple concurrent workers execute agents simultaneously.

When 10 workers call the LLM at once with a 5 RPS limit:
- 5 calls acquire tokens immediately
- Remaining 5 workers block cleanly until tokens refill, instead of flooding
  the API with 429 rejections.
"""

from __future__ import annotations
import threading
import time
from ..config import settings


class TokenBucketRateLimiter:
    """Thread-safe Token Bucket rate limiter."""

    def __init__(self, rate_per_sec: float = 5.0, capacity: int = 5):
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be > 0")
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.rate_per_sec = float(rate_per_sec)
        self.capacity = float(capacity)
        self._tokens = float(capacity)
        self._last_refill = time.monotonic()
        self._cond = threading.Condition()
        self._total_acquired = 0
        self._total_waited = 0

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self._last_refill)
        if elapsed > 0:
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate_per_sec)
            self._last_refill = now

    def acquire(self, tokens: float = 1.0, timeout: float = 30.0) -> bool:
        """
        Block until `tokens` are available or `timeout` seconds elapse.
        Returns True if acquired, False on timeout.
        """
        deadline = time.monotonic() + timeout
        with self._cond:
            waited_once = False
            while True:
                now = time.monotonic()
                self._refill(now)
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    self._total_acquired += 1
                    return True

                remaining = deadline - now
                if remaining <= 0:
                    return False

                if not waited_once:
                    self._total_waited += 1
                    waited_once = True

                needed = tokens - self._tokens
                wait_sec = min(remaining, needed / self.rate_per_sec)
                self._cond.wait(timeout=max(0.005, wait_sec))

    def reconfigure(self, rate_per_sec: float | None = None, capacity: int | None = None) -> None:
        with self._cond:
            if rate_per_sec is not None and rate_per_sec > 0:
                self.rate_per_sec = float(rate_per_sec)
            if capacity is not None and capacity >= 1:
                self.capacity = float(capacity)
                self._tokens = min(self._tokens, self.capacity)
            self._cond.notify_all()

    def stats(self) -> dict:
        with self._cond:
            self._refill(time.monotonic())
            return {
                "rate_per_sec": self.rate_per_sec,
                "capacity": int(self.capacity),
                "tokens_available": round(self._tokens, 2),
                "total_acquired": self._total_acquired,
                "total_waited": self._total_waited,
            }


llm_rate_limiter = TokenBucketRateLimiter(
    rate_per_sec=settings.LLM_RATE_LIMIT_RPS,
    capacity=settings.LLM_RATE_LIMIT_BURST,
)
