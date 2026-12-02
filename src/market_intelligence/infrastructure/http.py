"""Outbound HTTP for market data providers.

One ``ProviderHttp`` per provider: host allowlist (SSRF), no auto-redirects,
response size cap, per-provider token bucket + concurrency semaphore, circuit
breaker, bounded retries with exponential backoff + full jitter honoring
``Retry-After`` (capped). Status mapping to stable error codes. URLs with
secrets are never logged.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.infrastructure.metrics import PROVIDER_LATENCY, PROVIDER_REQUESTS
from market_intelligence.models.common import sanitize_url

logger = logging.getLogger(__name__)

MAX_REDIRECTS = 3
MAX_RETRY_AFTER_SECONDS = 30.0


@dataclass
class ProviderLimits:
    host: str
    requests_per_minute: int
    max_concurrent: int = 4
    timeout_seconds: float = 10.0
    max_retries: int = 3
    breaker_failures: int = 5
    breaker_cooldown_seconds: float = 60.0
    max_response_bytes: int = 20 * 1024 * 1024


@dataclass
class _Breaker:
    consecutive_failures: int = 0
    opened_at: float | None = None


class ProviderHttp:
    """Bounded, allowlisted async HTTP client for a single provider host."""

    def __init__(self, provider: str, limits: ProviderLimits) -> None:
        self.provider = provider
        self.limits = limits
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(limits.timeout_seconds),
            follow_redirects=False,
            verify=True,
            limits=httpx.Limits(max_connections=limits.max_concurrent * 2),
        )
        self._rate = limits.requests_per_minute / 60.0
        self._capacity = float(limits.requests_per_minute)
        self._tokens = self._capacity
        self._last = time.monotonic()
        self._semaphore = asyncio.Semaphore(limits.max_concurrent)
        self._breaker = _Breaker()

    async def aclose(self) -> None:
        await self._client.aclose()

    def _throttle(self) -> None:
        now = time.monotonic()
        self._tokens = min(self._capacity, self._tokens + (now - self._last) * self._rate)
        self._last = now
        if self._tokens < 1.0:
            raise AppError(
                ErrorCode.RATE_LIMITED,
                f"Local rate budget for provider {self.provider} exhausted",
                retryable=True,
            )
        self._tokens -= 1.0

    def _check_breaker(self) -> None:
        b = self._breaker
        if b.opened_at is None:
            return
        if time.monotonic() - b.opened_at >= self.limits.breaker_cooldown_seconds:
            # half-open: let one probe through
            b.opened_at = None
            b.consecutive_failures = 0
            return
        PROVIDER_REQUESTS.labels(provider=self.provider, outcome="circuit_open").inc()
        raise AppError(
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"Provider {self.provider} circuit breaker is open",
            retryable=True,
        )

    def _on_failure(self) -> None:
        self._breaker.consecutive_failures += 1
        if self._breaker.consecutive_failures >= self.limits.breaker_failures:
            self._breaker.opened_at = time.monotonic()
            logger.warning(
                "provider_circuit_open provider=%s",
                self.provider,
            )

    def _on_success(self) -> None:
        self._breaker.consecutive_failures = 0
        self._breaker.opened_at = None

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("retry-after")
        if raw is None:
            return None
        try:
            return min(float(raw), MAX_RETRY_AFTER_SECONDS)
        except ValueError:
            return None

    def _check_allowed(self, url: httpx.URL) -> None:
        if url.host != self.limits.host:
            raise AppError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                f"Redirect to non-allowlisted host blocked ({self.provider})",
            )

    async def _request_once(
        self, path: str, params: Mapping[str, Any] | None, headers: Mapping[str, str] | None
    ) -> httpx.Response:
        url = f"https://{self.limits.host}{path}"
        response = await self._client.get(url, params=params, headers=headers)
        redirects = 0
        while response.is_redirect:
            if redirects >= MAX_REDIRECTS:
                raise AppError(
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    f"Provider {self.provider} exceeded redirect limit",
                )
            location = response.headers.get("location", "")
            next_url = httpx.URL(location)
            if not next_url.host:  # relative redirect
                next_url = response.url.join(location)
            self._check_allowed(next_url)
            response = await self._client.get(next_url)
            redirects += 1
        return response

    def _map_status(self, response: httpx.Response) -> httpx.Response:
        code = response.status_code
        if code < 400:
            self._on_success()
            return response
        safe_url = sanitize_url(str(response.url))
        if code == 401:
            raise AppError(ErrorCode.UNAUTHORIZED, f"Provider {self.provider} rejected credentials")
        if code == 403:
            raise AppError(
                ErrorCode.DATA_NOT_ENTITLED,
                f"Provider {self.provider} entitlement denied for {safe_url}",
            )
        if code == 404:
            raise AppError(ErrorCode.NOT_FOUND, f"Provider {self.provider}: resource not found")
        if code == 429:
            raise AppError(
                ErrorCode.RATE_LIMITED,
                f"Provider {self.provider} rate limited the request",
                retryable=True,
            )
        raise AppError(
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"Provider {self.provider} returned HTTP {code}",
            retryable=True,
        )

    async def get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """GET with throttling, breaker, capped retries (idempotent GETs only)."""
        self._check_breaker()
        self._throttle()
        attempt = 0
        while True:
            attempt += 1
            start = time.perf_counter()
            try:
                async with self._semaphore:
                    response = await self._request_once(path, params, headers)
                # size cap
                body = response.content
                if len(body) > self.limits.max_response_bytes:
                    self._on_failure()
                    raise AppError(
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        f"Provider {self.provider} response exceeded size cap",
                    )
            except httpx.TimeoutException:
                PROVIDER_REQUESTS.labels(provider=self.provider, outcome="retried").inc()
                self._on_failure()
                if attempt > self.limits.max_retries:
                    raise AppError(
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        f"Provider {self.provider} timed out",
                        retryable=True,
                    ) from None
                await self._backoff(attempt)
                continue
            except httpx.HTTPError as exc:
                PROVIDER_REQUESTS.labels(provider=self.provider, outcome="error").inc()
                self._on_failure()
                raise AppError(
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    f"Provider {self.provider} connection error",
                    retryable=True,
                ) from exc
            finally:
                PROVIDER_LATENCY.labels(provider=self.provider).observe(time.perf_counter() - start)

            code = response.status_code
            retryable = code == 429 or code >= 500
            if retryable:
                # only upstream instability (429/5xx) counts toward the
                # breaker; 4xx domain errors must not trip it
                self._on_failure()
            if retryable and attempt <= self.limits.max_retries:
                PROVIDER_REQUESTS.labels(provider=self.provider, outcome="retried").inc()
                wait = self._retry_after(response)
                if wait is None:
                    wait = self._backoff_delay(attempt)
                await asyncio.sleep(wait)
                continue
            PROVIDER_REQUESTS.labels(
                provider=self.provider, outcome="ok" if code < 400 else "error"
            ).inc()
            return self._map_status(response)

    @staticmethod
    def _backoff_delay(attempt: int) -> float:
        # exponential base with full jitter
        return random.uniform(0, min(2.0**attempt, 8.0))  # noqa: S311 - not crypto

    async def _backoff(self, attempt: int) -> None:
        await asyncio.sleep(self._backoff_delay(attempt))

    async def get_json(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        response = await self.get(path, params=params, headers=headers)
        try:
            return response.json()
        except ValueError as exc:
            raise AppError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                f"Provider {self.provider} returned non-JSON body",
            ) from exc
