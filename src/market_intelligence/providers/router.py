"""ProviderRouter: per-data-type fallback preserving provenance.

The router picks the first provider (in order) whose declared capabilities
cover the request and whose scope constraints pass (e.g. Finnhub quotes only
for US MICs). It never merges partial results across providers inside one
series — each call is served by a single provider whose SourceRef travels
with the result. A provider that fails with an *upstream* error
(RATE_LIMITED/UPSTREAM_UNAVAILABLE) yields to the next candidate;
domain errors (INVALID_INPUT, NOT_FOUND, DATA_NOT_ENTITLED) propagate so the
caller sees the real cause.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.models.domain import parse_instrument_id
from market_intelligence.providers.base import (
    MarketDataProvider,
    ProviderResult,
)

if TYPE_CHECKING:
    from market_intelligence.models.domain import EntitlementStatus

logger = logging.getLogger(__name__)

T = TypeVar("T")


@dataclass
class CoverageRegistry:
    """Learned facts about provider coverage (e.g. 403s observed)."""

    entitlements: dict[tuple[str, str], str] = field(default_factory=dict)

    def record(self, provider: str, instrument_id: str, status: str) -> None:
        self.entitlements[(provider, instrument_id)] = status

    def status_for(self, provider: str, instrument_id: str) -> EntitlementStatus:
        value = self.entitlements.get((provider, instrument_id), "unknown")
        return value  # type: ignore[return-value]


UPSTREAM_FALLBACK_CODES = {ErrorCode.UPSTREAM_UNAVAILABLE, ErrorCode.RATE_LIMITED}


class ProviderRouter:
    def __init__(
        self,
        providers: list[MarketDataProvider],
        registry: CoverageRegistry | None = None,
    ) -> None:
        self.providers = providers
        self.registry = registry or CoverageRegistry()

    def candidates(
        self,
        capability: str,
        instrument_id: str | None = None,
        preferred: list[str] | None = None,
    ) -> list[MarketDataProvider]:
        out = []
        for p in self.providers:
            if not getattr(p.capabilities, capability, False):
                continue
            if instrument_id is not None:
                iid = parse_instrument_id(instrument_id)
                if p.capabilities.quote_us_only and capability in ("quote", "fundamentals_current"):
                    from market_intelligence.models.domain import US_MICS

                    if iid.mic not in US_MICS:
                        continue
            out.append(p)
        if preferred:
            order = {name: i for i, name in enumerate(preferred)}
            out.sort(key=lambda p: order.get(p.name, len(order)))
        return out

    async def call(
        self,
        capability: str,
        method: Callable[[MarketDataProvider], Awaitable[ProviderResult[T]]],
        instrument_id: str | None = None,
        preferred: list[str] | None = None,
    ) -> ProviderResult[T]:
        last_error: AppError | None = None
        tried = self.candidates(capability, instrument_id, preferred)
        if not tried:
            raise AppError(
                ErrorCode.DATA_NOT_ENTITLED,
                f"No configured provider supports '{capability}' for this request",
            )
        for provider in tried:
            try:
                result = await method(provider)
            except AppError as err:
                if err.code == ErrorCode.DATA_NOT_ENTITLED and instrument_id:
                    self.registry.record(provider.name, instrument_id, "not_entitled")
                if err.code in UPSTREAM_FALLBACK_CODES:
                    logger.warning(
                        "provider_fallback provider=%s capability=%s code=%s",
                        provider.name,
                        capability,
                        err.code,
                    )
                    last_error = err
                    continue
                raise
            if instrument_id:
                self.registry.record(provider.name, instrument_id, "entitled")
            return result
        assert last_error is not None
        raise last_error


def build_providers(settings: Any, cache: Any) -> tuple[dict[str, MarketDataProvider], list[Any]]:
    """Construct configured providers and their HTTP clients (for shutdown)."""
    from market_intelligence.infrastructure.http import ProviderHttp, ProviderLimits
    from market_intelligence.providers.ecb import EcbProvider
    from market_intelligence.providers.edgar import SecEdgarProvider
    from market_intelligence.providers.finnhub import FinnhubProvider
    from market_intelligence.providers.twelvedata import TwelveDataProvider

    providers: dict[str, MarketDataProvider] = {}
    clients: list[ProviderHttp] = []

    def client(host: str, rpm: int, name: str) -> ProviderHttp:
        c = ProviderHttp(
            name,
            ProviderLimits(
                host=host,
                requests_per_minute=rpm,
                timeout_seconds=settings.market_request_timeout_seconds,
                max_retries=settings.market_provider_max_retries,
                breaker_failures=settings.market_circuit_breaker_failures,
                breaker_cooldown_seconds=settings.market_circuit_breaker_cooldown_seconds,
                max_response_bytes=settings.market_max_response_bytes,
            ),
        )
        clients.append(c)
        return c

    if settings.twelvedata_api_key.get_secret_value():
        providers["twelvedata"] = TwelveDataProvider(
            client(
                "api.twelvedata.com",
                settings.market_twelvedata_rate_limit_per_minute,
                "twelvedata",
            ),
            settings,
        )
    if settings.finnhub_api_key.get_secret_value():
        providers["finnhub"] = FinnhubProvider(
            client("finnhub.io", settings.market_finnhub_rate_limit_per_minute, "finnhub"),
            settings,
        )
    if settings.market_sec_user_agent:
        providers["sec_edgar"] = SecEdgarProvider(
            client("www.sec.gov", settings.market_sec_rate_limit_per_minute, "sec_edgar"),
            client("data.sec.gov", settings.market_sec_rate_limit_per_minute, "sec_edgar"),
            settings,
            cache,
        )
    if settings.market_ecb_enabled:
        providers["ecb"] = EcbProvider(
            client("data-api.ecb.europa.eu", settings.market_ecb_rate_limit_per_minute, "ecb")
        )
    return providers, clients
