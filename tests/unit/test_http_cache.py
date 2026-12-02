"""ProviderHttp: status mapping, retries honoring Retry-After, circuit
breaker, redirect allowlist, size cap. Cache: TTL, stale, disabled."""

from __future__ import annotations

from typing import Any

import anyio
import httpx
import pytest
import respx

from market_intelligence.infrastructure.cache import Cache, InMemoryCache, build_cache
from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.infrastructure.http import ProviderHttp, ProviderLimits


def _client(**over: object) -> ProviderHttp:
    kwargs: dict[str, Any] = {
        "host": "api.test",
        "requests_per_minute": 10_000,
        "max_retries": 2,
        "breaker_failures": 2,
        "breaker_cooldown_seconds": 0.05,
        "max_response_bytes": 1024 * 1024,
    }
    kwargs.update(over)
    return ProviderHttp("testprov", ProviderLimits(**kwargs))


async def test_status_mapping() -> None:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        router.get("https://api.test/e401").mock(return_value=httpx.Response(401))
        router.get("https://api.test/e403").mock(return_value=httpx.Response(403))
        router.get("https://api.test/e404").mock(return_value=httpx.Response(404))
        http = _client()
        with pytest.raises(AppError) as e:
            await http.get("/e401")
        assert e.value.code == ErrorCode.UNAUTHORIZED
        with pytest.raises(AppError) as e:
            await http.get("/e403")
        assert e.value.code == ErrorCode.DATA_NOT_ENTITLED
        with pytest.raises(AppError) as e:
            await http.get("/e404")
        assert e.value.code == ErrorCode.NOT_FOUND
        await http.aclose()


async def test_retry_honors_retry_after() -> None:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(1)
            if len(calls) == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, json={"ok": True})

        router.get("https://api.test/r").mock(side_effect=handler)
        http = _client()
        resp = await http.get("/r")
        assert resp.status_code == 200 and len(calls) == 2
        await http.aclose()


async def test_rate_limited_after_retries() -> None:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        router.get("https://api.test/rl").mock(return_value=httpx.Response(429))
        http = _client()
        with pytest.raises(AppError) as e:
            await http.get("/rl")
        assert e.value.code == ErrorCode.RATE_LIMITED and e.value.retryable
        await http.aclose()


async def test_circuit_breaker_opens() -> None:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        router.get("https://api.test/x").mock(return_value=httpx.Response(500))
        http = _client(breaker_failures=1, max_retries=0)
        with pytest.raises(AppError) as e:
            await http.get("/x")
        assert e.value.code == ErrorCode.UPSTREAM_UNAVAILABLE
        # breaker now open: next call fails fast without hitting the route
        with pytest.raises(AppError) as e:
            await http.get("/x")
        assert e.value.code == ErrorCode.UPSTREAM_UNAVAILABLE
        await http.aclose()


async def test_redirect_to_disallowed_host_blocked() -> None:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        router.get("https://api.test/redir").mock(
            return_value=httpx.Response(302, headers={"Location": "https://evil.test/x"})
        )
        http = _client()
        with pytest.raises(AppError) as e:
            await http.get("/redir")
        assert "non-allowlisted" in e.value.message
        await http.aclose()


async def test_size_cap() -> None:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        big = "x" * 2048
        router.get("https://api.test/big").mock(return_value=httpx.Response(200, text=big))
        http = _client(max_response_bytes=100)
        with pytest.raises(AppError) as e:
            await http.get("/big")
        assert e.value.code == ErrorCode.UPSTREAM_UNAVAILABLE
        await http.aclose()


async def test_cache_ttl_and_stale() -> None:
    backend = InMemoryCache()
    cache = Cache(True, backend)
    await cache.set("k", {"v": 1}, ttl_seconds=0.01)
    assert await cache.get("k") == {"v": 1}
    await anyio.sleep(0.05)
    assert await cache.get("k") is None
    assert await cache.get_stale("k") == {"v": 1}


async def test_cache_disabled() -> None:
    cache = build_cache(False, "")
    await cache.set("k", 1, 10)
    assert await cache.get("k") is None
    assert await cache.get_stale("k") is None


def test_cache_key_stable() -> None:
    from market_intelligence.infrastructure.cache import cache_key

    a = cache_key("q", {"id": "US:AAPL:XNAS", "x": 1})
    b = cache_key("q", {"x": 1, "id": "US:AAPL:XNAS"})
    assert a == b and a.startswith("q:")
