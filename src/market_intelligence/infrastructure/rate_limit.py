"""In-memory per-identity token bucket plus a global concurrency semaphore."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field

import anyio

from market_intelligence.infrastructure.errors import AppError, ErrorCode


@dataclass
class _Bucket:
    tokens: float
    last: float = field(default_factory=time.monotonic)


class RateLimiter:
    def __init__(self, per_minute: int, max_concurrent: int) -> None:
        self._rate = per_minute / 60.0
        self._capacity = float(per_minute)
        self._buckets: dict[str, _Bucket] = defaultdict(lambda: _Bucket(self._capacity))
        self._semaphore = anyio.Semaphore(max_concurrent)

    def check(self, identity: str) -> None:
        bucket = self._buckets[identity]
        now = time.monotonic()
        bucket.tokens = min(self._capacity, bucket.tokens + (now - bucket.last) * self._rate)
        bucket.last = now
        if bucket.tokens < 1.0:
            raise AppError(
                ErrorCode.RATE_LIMITED,
                "Rate limit exceeded for this identity",
                retryable=True,
            )
        bucket.tokens -= 1.0

    @property
    def semaphore(self) -> anyio.Semaphore:
        return self._semaphore
