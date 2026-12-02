"""Provider interface: capability declarations + typed results."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, TypeVar

from market_intelligence.models.common import SourceRef
from market_intelligence.models.domain import (
    Bar,
    CorporateAction,
    FinancialFact,
    Instrument,
    Quote,
)

T = TypeVar("T")


@dataclass
class ProviderResult[T]:
    data: T
    source: SourceRef
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ProviderCapabilities:
    """What an adapter truly supports; unset capabilities are never faked."""

    search: bool = False
    quote: bool = False
    quote_us_only: bool = False
    bars: bool = False
    fx_current: bool = False
    fx_historical: bool = False
    dividends: bool = False
    splits: bool = False
    fundamentals_current: bool = False
    fundamentals_point_in_time: bool = False
    statements: bool = False
    statements_point_in_time: bool = False
    earnings_calendar: bool = False
    recommendations: bool = False
    market_state: bool = False
    earliest_timestamp: bool = False


@dataclass
class BarsResult:
    bars: list[Bar]
    exchange_timezone: str | None
    currency: str | None
    earliest_timestamp: str | None = None


@dataclass
class FxRate:
    base: str
    quote: str
    rate: Decimal
    at: datetime


@dataclass
class RawMarketState:
    name: str
    mic: str | None
    country: str | None
    is_open: bool
    time_to_open: str | None = None
    time_to_close: str | None = None


@dataclass
class Fundamentals:
    """Current (non point-in-time) fundamentals; null fields allowed."""

    market_cap: Decimal | None = None
    currency: str | None = None
    pe_trailing: float | None = None
    pe_forward: float | None = None
    price_to_sales: float | None = None
    price_to_book: float | None = None
    enterprise_to_ebitda: float | None = None
    dividend_yield: float | None = None
    beta: float | None = None
    shares_outstanding: int | None = None
    week52_high: Decimal | None = None
    week52_low: Decimal | None = None
    eps_ttm: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class EarningsEvent:
    symbol: str
    date: date
    hour: str | None = None
    eps_estimate: float | None = None
    eps_actual: float | None = None
    revenue_estimate: Decimal | None = None
    revenue_actual: Decimal | None = None
    confirmed: bool = False


@dataclass
class RecommendationPeriod:
    period: str  # provider period label, e.g. "2026-11-01" or "0m"
    strong_buy: int | None = None
    buy: int | None = None
    hold: int | None = None
    sell: int | None = None
    strong_sell: int | None = None


class MarketDataProvider:
    """Base adapter. Subclasses declare ``name`` and ``capabilities``."""

    name: str = "abstract"
    capabilities: ProviderCapabilities = ProviderCapabilities()

    async def search(self, query: str, outputsize: int) -> ProviderResult[list[Instrument]]:
        raise NotImplementedError

    async def get_quote(self, instrument_id: str) -> ProviderResult[Quote]:
        raise NotImplementedError

    async def get_bars(
        self,
        instrument_id: str,
        interval: str,
        start: datetime,
        end: datetime,
        adjustment: str,
        outputsize: int,
    ) -> ProviderResult[BarsResult]:
        raise NotImplementedError

    async def get_fx_current(self, base: str, quote: str) -> ProviderResult[FxRate]:
        raise NotImplementedError

    async def get_fx_historical(self, base: str, quote: str, at: date) -> ProviderResult[FxRate]:
        raise NotImplementedError

    async def get_dividends(
        self, instrument_id: str, start: date, end: date
    ) -> ProviderResult[list[CorporateAction]]:
        raise NotImplementedError

    async def get_splits(
        self, instrument_id: str, start: date, end: date
    ) -> ProviderResult[list[CorporateAction]]:
        raise NotImplementedError

    async def get_fundamentals(self, instrument_id: str) -> ProviderResult[Fundamentals]:
        raise NotImplementedError

    async def get_statements(
        self,
        instrument_id: str,
        statement_type: str,
        frequency: str,
        as_of: date | None,
    ) -> ProviderResult[list[FinancialFact]]:
        raise NotImplementedError

    async def get_market_state(self) -> ProviderResult[list[RawMarketState]]:
        raise NotImplementedError

    async def get_earnings_calendar(
        self, start: date, end: date, symbols: list[str] | None
    ) -> ProviderResult[list[EarningsEvent]]:
        raise NotImplementedError

    async def get_recommendations(
        self, instrument_id: str, as_of: date | None
    ) -> ProviderResult[list[RecommendationPeriod]]:
        raise NotImplementedError

    async def get_earliest_timestamp(
        self, instrument_id: str, interval: str
    ) -> ProviderResult[str]:
        raise NotImplementedError
