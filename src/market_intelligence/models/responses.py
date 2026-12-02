"""Per-tool ``data`` payload models."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import Field

from market_intelligence.models.common import Methodology, Money, StrictModel
from market_intelligence.models.domain import (
    Bar,
    CorporateAction,
    DataCoverage,
    DataMode,
    FinancialFact,
    Instrument,
    PriceType,
    Quote,
)


class SearchData(StrictModel):
    instruments: list[Instrument]
    ambiguous_count: int = 0
    ambiguity_groups: list[str] = Field(default_factory=list)


class CoverageData(StrictModel):
    coverage: list[DataCoverage]


class QuoteData(StrictModel):
    quote: Quote


class ItemError(StrictModel):
    instrument_id: str
    code: str
    message: str


class QuotesData(StrictModel):
    quotes: list[Quote]
    errors: list[ItemError] = Field(default_factory=list)


class BarsData(StrictModel):
    instrument_id: str
    interval: str
    adjustment: str
    currency: str | None = None
    bars: list[Bar]
    possible_gaps: list[str] = Field(default_factory=list)
    possible_gaps_note: str | None = None
    truncated_by_provider: bool = False


class FxRateData(StrictModel):
    base: str
    quote: str
    rate: Money
    at: datetime
    price_type: PriceType
    data_mode: DataMode
    provider: str
    note: str | None = None


class IndicatorPoint(StrictModel):
    at: datetime
    values: dict[str, float | None]


class IndicatorResult(StrictModel):
    name: str
    parameters: dict[str, Any]
    points: list[IndicatorPoint]
    insufficient_warmup: bool = False


class IndicatorsData(StrictModel):
    instrument_id: str
    interval: str
    adjustment: str
    start: date
    end: date
    indicators: list[IndicatorResult]


class BenchmarkQuote(StrictModel):
    instrument_id: str
    proxy_type: str = "etf_proxy"
    last: Money | None = None
    change_pct: float | None = None
    currency: str | None = None
    market_state: str = "unknown"
    provider: str | None = None
    as_of: datetime | None = None


class ExchangeState(StrictModel):
    name: str
    mic: str | None = None
    country: str | None = None
    is_open: bool
    time_to_open: str | None = None
    time_to_close: str | None = None


class OverviewData(StrictModel):
    region: str
    benchmarks: list[BenchmarkQuote]
    benchmark_errors: list[ItemError] = Field(default_factory=list)
    market_states: list[ExchangeState]


class FundamentalsData(StrictModel):
    instrument_id: str
    provider: str
    market_cap: Money | None = None
    currency: str | None = None
    pe_trailing: float | None = None
    pe_forward: float | None = None
    price_to_sales: float | None = None
    price_to_book: float | None = None
    enterprise_to_ebitda: float | None = None
    dividend_yield: float | None = None
    beta: float | None = None
    shares_outstanding: int | None = None
    week52_high: Money | None = None
    week52_low: Money | None = None
    eps_ttm: float | None = None
    point_in_time: bool = False


class StatementsData(StrictModel):
    instrument_id: str
    statement_type: str
    frequency: str
    point_in_time: bool
    as_of: date | None = None
    facts: list[FinancialFact]


class CorporateActionsData(StrictModel):
    instrument_id: str
    start: date
    end: date
    actions: list[CorporateAction]


class DividendItem(StrictModel):
    ex_date: date
    amount: Money | None = None
    currency: str | None = None


class DividendsData(StrictModel):
    instrument_id: str
    dividends: list[DividendItem]
    observed_frequency: str | None = None
    currency: str | None = None


class EarningsEventItem(StrictModel):
    symbol: str
    instrument_id: str | None = None
    date: date
    hour: str | None = None
    eps_estimate: float | None = None
    eps_actual: float | None = None
    revenue_estimate: Money | None = None
    revenue_actual: Money | None = None
    confirmed: bool = False


class EarningsData(StrictModel):
    start: date
    end: date
    events: list[EarningsEventItem]


class EstimatePeriod(StrictModel):
    period: str
    strong_buy: int | None = None
    buy: int | None = None
    hold: int | None = None
    sell: int | None = None
    strong_sell: int | None = None
    sample_size: int | None = None


class EstimatesData(StrictModel):
    instrument_id: str
    provider: str
    periods: list[EstimatePeriod]
    note: str


class ScreenItem(StrictModel):
    instrument_id: str
    fields: dict[str, float | None]


class UniverseCoverage(StrictModel):
    requested: int
    evaluated: int
    missing_data: list[str] = Field(default_factory=list)


class ScreenData(StrictModel):
    matches: list[ScreenItem]
    universe_coverage: UniverseCoverage
    note: str


class AssetMetrics(StrictModel):
    instrument_id: str
    currency: str
    total_return: float | None = None
    annualized_return: float | None = None
    annualized_vol: float | None = None
    max_drawdown: float | None = None
    correlation_vs_benchmark: float | None = None
    beta_vs_benchmark: float | None = None


class CompareData(StrictModel):
    base_currency: str
    start: date
    end: date
    common_dates: int
    adjustment: str
    assets: list[AssetMetrics]
    methodology: Methodology
