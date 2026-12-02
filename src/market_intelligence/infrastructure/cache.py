"""TTL cache: in-memory default, Redis backend when MARKET_REDIS_URL is set.

Enabled only when MARKET_CACHE_ENABLED=true. Values are JSON-serializable
payloads; keys embed provider, instrument and request parameters (built by
callers via ``cache_key``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from typing import Any, Protocol

from market_intelligence.infrastructure.metrics import CACHE_EVENTS

logger = logging.getLogger(__name__)


def cache_key(namespace: str, params: dict[str, Any]) -> str:
    canonical = json.dumps(params, sort_keys=True, default=str)
    return f"{namespace}:{hashlib.sha256(canonical.encode()).hexdigest()[:24]}"


class CacheBackend(Protocol):
    async def get(self, key: str) -> Any | None: ...
    async def get_stale(self, key: str) -> Any | None: ...
    async def set(self, key: str, value: Any, ttl_seconds: float) -> None: ...
    async def aclose(self) -> None: ...


class InMemoryCache:
    def __init__(self, max_entries: int = 4096, stale_grace_seconds: float = 86400) -> None:
        self._store: dict[str, tuple[float, float, Any]] = {}
        self._max = max_entries
        self._stale_grace = stale_grace_seconds
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Any | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        expires, stale_until, value = entry
        now = time.monotonic()
        if expires < now:
            # keep the entry for get_stale until the grace window ends
            if stale_until < now:
                del self._store[key]
            return None
        return value

    async def get_stale(self, key: str) -> Any | None:
        """Return a value even if its TTL lapsed (used by allow_stale)."""
        entry = self._store.get(key)
        if entry is None:
            return None
        _, stale_until, value = entry
        if stale_until < time.monotonic():
            del self._store[key]
            return None
        return value

    async def set(self, key: str, value: Any, ttl_seconds: float) -> None:
        async with self._lock:
            if len(self._store) >= self._max:
                # evict dead entries, then expired ones, then oldest
                now = time.monotonic()
                for k in [k for k, (_, su, _) in self._store.items() if su < now]:
                    del self._store[k]
                if len(self._store) >= self._max:
                    for k in [k for k, (exp, _, _) in self._store.items() if exp < now]:
                        del self._store[k]
                if len(self._store) >= self._max:
                    oldest = min(self._store, key=lambda k: self._store[k][0])
                    del self._store[oldest]
            now = time.monotonic()
            self._store[key] = (
                now + ttl_seconds,
                now + ttl_seconds + self._stale_grace,
                value,
            )

    async def aclose(self) -> None:
        return None


class RedisCache:
    def __init__(self, url: str) -> None:
        from redis import asyncio as aioredis

        self._redis = aioredis.from_url(url, decode_responses=True)

    async def get(self, key: str) -> Any | None:
        raw = await self._redis.get(key)
        return json.loads(raw) if raw is not None else None

    async def get_stale(self, key: str) -> Any | None:
        raw = await self._redis.get(f"{key}:stale")
        return json.loads(raw) if raw is not None else None

    async def set(self, key: str, value: Any, ttl_seconds: float) -> None:
        payload = json.dumps(value, default=str)
        await self._redis.set(key, payload, ex=max(1, int(ttl_seconds)))
        # shadow key keeps the last value readable after the TTL lapses
        await self._redis.set(f"{key}:stale", payload, ex=max(1, int(ttl_seconds) + 86400))

    async def aclose(self) -> None:
        await self._redis.aclose()


class Cache:
    """Facade honoring MARKET_CACHE_ENABLED; no-op when disabled."""

    def __init__(self, enabled: bool, backend: CacheBackend | None) -> None:
        self.enabled = enabled and backend is not None
        self._backend = backend

    async def get(self, key: str) -> Any | None:
        if not self.enabled or self._backend is None:
            return None
        value = await self._backend.get(key)
        CACHE_EVENTS.labels(event="hit" if value is not None else "miss").inc()
        return value

    async def get_stale(self, key: str) -> Any | None:
        if not self.enabled or self._backend is None:
            return None
        value = await self._backend.get_stale(key)
        if value is not None:
            CACHE_EVENTS.labels(event="stale_fallback").inc()
        return value

    async def set(self, key: str, value: Any, ttl_seconds: float) -> None:
        if not self.enabled or self._backend is None:
            return
        await self._backend.set(key, value, ttl_seconds)

    async def aclose(self) -> None:
        if self._backend is not None:
            await self._backend.aclose()


def build_cache(enabled: bool, redis_url: str) -> Cache:
    if not enabled:
        return Cache(False, None)
    backend: CacheBackend
    if redis_url:
        try:
            backend = RedisCache(redis_url)
        except Exception:
            logger.warning("redis_cache_unavailable falling back to memory")
            backend = InMemoryCache()
    else:
        backend = InMemoryCache()
    return Cache(True, backend)
