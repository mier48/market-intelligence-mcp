"""MCP tool registration. All market_* tools are read-only and idempotent;
they reach external providers so open_world_hint=True."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.infrastructure.rate_limit import RateLimiter
from market_intelligence.infrastructure.tool_wrapper import execute_tool
from market_intelligence.models.common import ToolResponse
from market_intelligence.models.responses import (
    BarsData,
    CompareData,
    CorporateActionsData,
    CoverageData,
    DividendsData,
    EarningsData,
    EstimatesData,
    FundamentalsData,
    FxRateData,
    IndicatorsData,
    OverviewData,
    QuoteData,
    QuotesData,
    ScreenData,
    SearchData,
    StatementsData,
)
from market_intelligence.services.indicators import IndicatorInput
from market_intelligence.services.market_service import MarketService

ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,  # reaches external market data providers
)

IntervalLit = Literal["1m", "5m", "15m", "1h", "1d", "1w", "1mo"]
AdjustmentLit = Literal["raw", "split_adjusted", "total_return"]


def register_tools(server: MCPServer[None], service: MarketService, limiter: RateLimiter) -> None:
    """Register all 16 market_* tools on the server."""

    @server.tool(
        name="market_search_assets",
        description=(
            "Search instruments by ticker/name. Returns all matches; sets "
            "ambiguous=true and ambiguity_groups when a symbol/name maps to "
            "several MICs or currencies — never auto-picks. Filters: "
            "asset_types, exchange_mic. limit default 20, max 50; cursor "
            "pagination. instrument_id = {COUNTRY}:{SYMBOL}:{MIC}."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_search_assets(
        query: Annotated[str, Field(min_length=1, description="Ticker, name or ISIN")],
        asset_types: Annotated[
            list[str] | None, Field(description="e.g. ['stock','etf','index']")
        ] = None,
        exchange_mic: Annotated[str | None, Field(description="ISO 10383 MIC filter")] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: str | None = None,
    ) -> ToolResponse[SearchData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_search_assets",
            limiter,
            lambda rid: service.search_assets(query, asset_types, exchange_mic, limit, cursor),
        )

    @server.tool(
        name="market_get_data_coverage",
        description=(
            "Report per instrument: provider capabilities, declared data_mode "
            "(from MARKET_DATA_MODE_BY_MIC, never inferred), history_start if "
            "the provider reports it, and entitlement_status learned from "
            "previous 403s."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_data_coverage(
        instrument_ids: Annotated[list[str], Field(min_length=1, max_length=50)],
    ) -> ToolResponse[CoverageData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_data_coverage",
            limiter,
            lambda rid: service.get_data_coverage(instrument_ids),
        )

    @server.tool(
        name="market_get_quote",
        description=(
            "Latest quote for instrument_id {COUNTRY}:{SYMBOL}:{MIC} with "
            "explicit freshness_status (fresh|stale|last_closed_session|unknown) "
            "and declared data_mode (real_time|delayed|end_of_day|unknown). "
            "require_real_time=true rejects non-real-time modes "
            "(DATA_NOT_ENTITLED, or STALE_DATA when the market is closed); "
            "max_age_seconds rejects aged quotes during open sessions. "
            "allow_stale may return a cached value on upstream failure with "
            "warning STALE_FALLBACK."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_quote(
        instrument_id: Annotated[str, Field(description="e.g. US:AAPL:XNAS")],
        require_real_time: bool = False,
        max_age_seconds: Annotated[int | None, Field(ge=1)] = None,
        session: str | None = None,
        allow_stale: bool = False,
    ) -> ToolResponse[QuoteData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_quote",
            limiter,
            lambda rid: service.get_quote(
                instrument_id, require_real_time, max_age_seconds, session, allow_stale
            ),
        )

    @server.tool(
        name="market_get_quotes",
        description=(
            "Batch quotes for up to 20 instrument_ids. Partial success: per-"
            "instrument errors are reported under data.errors while successful "
            "quotes are returned normally."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_quotes(
        instrument_ids: Annotated[list[str], Field(min_length=1, max_length=20)],
        require_real_time: bool = False,
        max_age_seconds: Annotated[int | None, Field(ge=1)] = None,
    ) -> ToolResponse[QuotesData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_quotes",
            limiter,
            lambda rid: service.get_quotes(instrument_ids, require_real_time, max_age_seconds),
        )

    @server.tool(
        name="market_get_historical_prices",
        description=(
            "OHLCV bars. interval: 1m|5m|15m|1h|1d|1w|1mo. adjustment: raw|"
            "split_adjusted|total_return (total_return maps to Twelve Data "
            "adjust=all per docs). Bars are OHLC-validated, deduplicated, "
            "ascending; missing weekdays reported as possible_gaps (may be "
            "holidays/halts — never filled). is_final=false for bars whose "
            "period hasn't ended (exchange tz). Max 1000 bars/page + cursor."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_historical_prices(
        instrument_id: str,
        start: date,
        end: date,
        interval: IntervalLit = "1d",
        adjustment: AdjustmentLit = "split_adjusted",
        limit: Annotated[int, Field(ge=1, le=1000)] = 200,
        cursor: str | None = None,
    ) -> ToolResponse[BarsData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_historical_prices",
            limiter,
            lambda rid: service.get_historical_prices(
                instrument_id, start, end, interval, adjustment, limit, cursor
            ),
        )

    @server.tool(
        name="market_get_fx_rate",
        description=(
            "FX rate base/quote (ISO 4217). Without 'at': current rate from "
            "the primary provider. With 'at': ECB EXR daily reference rate for "
            "that date (or previous publication day, warned) — a reference "
            "rate, explicitly not an executable quote; non-EUR crosses via "
            "EUR triangulation."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_fx_rate(
        base: Annotated[str, Field(min_length=3, max_length=3)],
        quote: Annotated[str, Field(min_length=3, max_length=3)],
        at: date | None = None,
    ) -> ToolResponse[FxRateData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_fx_rate",
            limiter,
            lambda rid: service.get_fx_rate(base, quote, at),
        )

    @server.tool(
        name="market_get_technical_indicators",
        description=(
            "Locally computed indicators: sma, ema (SMA-seeded), rsi (Wilder), "
            "macd(12,26,9), atr (Wilder), bollinger (population std), "
            "realized_volatility (annualized by interval). Max 10 indicators. "
            "Warm-up bars are fetched before `start`; insufficient warm-up "
            "yields null values + reason, never fabricated."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_technical_indicators(
        instrument_id: str,
        start: date,
        end: date,
        interval: IntervalLit = "1d",
        indicators: Annotated[
            list[IndicatorInput] | None, Field(min_length=1, max_length=10)
        ] = None,
        adjustment: AdjustmentLit = "split_adjusted",
    ) -> ToolResponse[IndicatorsData]:
        if not indicators:
            raise AppError(ErrorCode.INVALID_INPUT, "indicators must not be empty")
        return await execute_tool(  # type: ignore[return-value]
            "market_get_technical_indicators",
            limiter,
            lambda rid: service.get_technical_indicators(
                instrument_id, start, end, interval, indicators, adjustment
            ),
        )

    @server.tool(
        name="market_get_market_overview",
        description=(
            "Regional market overview: benchmark ETFs (from "
            "MARKET_OVERVIEW_BENCHMARKS_{US,EU} or explicit benchmark_ids; "
            "labeled proxy_type=etf_proxy) with latest quotes, plus market "
            "open/closed state per exchange."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_market_overview(
        region: Annotated[str | None, Field(description="us | eu")] = None,
        benchmark_ids: Annotated[list[str] | None, Field(max_length=20)] = None,
    ) -> ToolResponse[OverviewData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_market_overview",
            limiter,
            lambda rid: service.get_market_overview(region, benchmark_ids),
        )

    @server.tool(
        name="market_get_fundamentals",
        description=(
            "Current fundamentals (market cap, multiples, dividend yield, "
            "beta, 52w range) from the configured provider. Historical as_of "
            "is rejected: no point-in-time fundamentals source is configured "
            "(never presents current data as historical)."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_fundamentals(
        instrument_id: str,
        as_of: date | None = None,
        period: str | None = None,
    ) -> ToolResponse[FundamentalsData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_fundamentals",
            limiter,
            lambda rid: service.get_fundamentals(instrument_id, as_of, period),
        )

    @server.tool(
        name="market_get_financial_statements",
        description=(
            "Financial facts by period and filing. statement_type: income|"
            "balance|cash_flow; frequency: annual|quarterly. With as_of: only "
            "SEC EDGAR (US issuers) returns point-in-time facts — only filings "
            "with filed <= as_of, restatements flagged. Without as_of: current "
            "statements via the configured provider (Twelve Data, NOT "
            "point-in-time — warning included)."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_financial_statements(
        instrument_id: str,
        statement_type: Literal["income", "balance", "cash_flow"],
        frequency: Literal["annual", "quarterly"] = "annual",
        periods: Annotated[int | None, Field(ge=1, le=40)] = None,
        as_of: date | None = None,
    ) -> ToolResponse[StatementsData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_financial_statements",
            limiter,
            lambda rid: service.get_financial_statements(
                instrument_id, statement_type, frequency, periods, as_of
            ),
        )

    @server.tool(
        name="market_get_corporate_actions",
        description=(
            "Splits and dividends with ex/effective/payment dates within "
            "[start, end]. types filter: dividend|split."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_corporate_actions(
        instrument_id: str,
        start: date,
        end: date,
        types: Annotated[list[Literal["dividend", "split"]] | None, Field(max_length=2)] = None,
    ) -> ToolResponse[CorporateActionsData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_corporate_actions",
            limiter,
            lambda rid: service.get_corporate_actions(instrument_id, start, end, types),
        )

    @server.tool(
        name="market_get_dividends",
        description=(
            "Dividends with ex_date, amount, currency, plus observed_frequency "
            "derived from ex_date intervals (weekly|monthly|quarterly|"
            "semi_annual|annual)."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_dividends(
        instrument_id: str,
        start: date,
        end: date,
    ) -> ToolResponse[DividendsData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_dividends",
            limiter,
            lambda rid: service.get_dividends(instrument_id, start, end),
        )

    @server.tool(
        name="market_get_earnings_calendar",
        description=(
            "Earnings dates in [start, end], optionally filtered by "
            "instrument_ids (matched on symbol). Cursor pagination."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_earnings_calendar(
        start: date,
        end: date,
        instrument_ids: Annotated[list[str] | None, Field(max_length=50)] = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
        cursor: str | None = None,
    ) -> ToolResponse[EarningsData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_earnings_calendar",
            limiter,
            lambda rid: service.get_earnings_calendar(start, end, instrument_ids, limit, cursor),
        )

    @server.tool(
        name="market_get_analyst_estimates",
        description=(
            "Analyst recommendation counts per period (strong_buy..strong_sell "
            "+ sample_size). No price targets are fabricated. Historical as_of "
            "filters to periods <= as_of."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_get_analyst_estimates(
        instrument_id: str,
        as_of: date | None = None,
        period: str | None = None,
    ) -> ToolResponse[EstimatesData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_get_analyst_estimates",
            limiter,
            lambda rid: service.get_analyst_estimates(instrument_id, as_of, period),
        )

    @server.tool(
        name="market_screen_stocks",
        description=(
            "Screen an explicit universe of instrument_ids (max "
            "MARKET_SCREEN_MAX_UNIVERSE=50, current data only — as_of must be "
            "absent). Filters on allowlisted fields {price, change_pct, "
            "volume, market_cap, pe_ratio, dividend_yield, beta, "
            "week52_high_distance, week52_low_distance} with ops gt|gte|lt|lte|"
            "eq|between, max 10. universe_coverage reports evaluated vs "
            "missing_data instruments (never silently excluded)."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_screen_stocks(
        universe: Annotated[list[str], Field(min_length=1, max_length=50)],
        filters: Annotated[list[dict[str, Any]] | None, Field(max_length=10)] = None,
        sort: Annotated[
            str | None, Field(description="field name, '-' prefix = descending")
        ] = None,
        as_of: date | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: str | None = None,
    ) -> ToolResponse[ScreenData]:
        if filters is None:
            filters = []
        if as_of is not None:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                "screen_stocks supports current data only; as_of must be absent",
            )
        return await execute_tool(  # type: ignore[return-value]
            "market_screen_stocks",
            limiter,
            lambda rid: service.screen_stocks(universe, filters, sort, limit, cursor),
        )

    @server.tool(
        name="market_compare_assets",
        description=(
            "Compare instruments over [start, end] on common trading dates "
            "(intersection, no filling), converted to base_currency via ECB "
            "daily reference rates (EUR triangulation; reference rates, not "
            "executable quotes). Metrics: total/annualized return, annualized "
            "vol, max drawdown, correlation/beta vs optional benchmark."
        ),
        annotations=ANNOTATIONS,
        structured_output=True,
    )
    async def market_compare_assets(
        instrument_ids: Annotated[list[str], Field(min_length=2, max_length=10)],
        start: date,
        end: date,
        base_currency: Annotated[str, Field(min_length=3, max_length=3)] = "EUR",
        benchmark_id: str | None = None,
    ) -> ToolResponse[CompareData]:
        return await execute_tool(  # type: ignore[return-value]
            "market_compare_assets",
            limiter,
            lambda rid: service.compare_assets(
                instrument_ids, start, end, base_currency.upper(), benchmark_id
            ),
        )
