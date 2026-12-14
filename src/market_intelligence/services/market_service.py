"""MarketService: orchestrates providers, cache, normalization, freshness."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from market_intelligence.config import Settings
from market_intelligence.infrastructure.cache import Cache, cache_key
from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.models.common import (
    Methodology,
    Pagination,
    SourceRef,
    ToolResponse,
    WarningItem,
    make_cursor,
    parse_cursor,
)
from market_intelligence.models.domain import (
    Bar,
    CorporateAction,
    DataCoverage,
    Instrument,
    Quote,
    parse_instrument_id,
)
from market_intelligence.models.responses import (
    AssetMetrics,
    BarsData,
    BenchmarkQuote,
    CompareData,
    CorporateActionsData,
    CoverageData,
    DividendItem,
    DividendsData,
    EarningsData,
    EarningsEventItem,
    EstimatePeriod,
    EstimatesData,
    ExchangeState,
    FundamentalsData,
    FxRateData,
    IndicatorPoint,
    IndicatorResult,
    IndicatorsData,
    ItemError,
    OverviewData,
    QuoteData,
    QuotesData,
    ScreenData,
    ScreenItem,
    SearchData,
    StatementsData,
    UniverseCoverage,
)
from market_intelligence.providers.router import ProviderRouter
from market_intelligence.services.indicators import (
    IndicatorInput,
    compute,
    indicator_lookback,
)
from market_intelligence.services.normalizer import (
    declared_data_mode,
    detect_gaps,
    evaluate_freshness,
    exchange_tz,
    mark_finality,
    validate_bars,
)

TD_PROVIDER_MAX_BARS = 5000
SCREEN_FIELDS = {
    "price",
    "change_pct",
    "volume",
    "market_cap",
    "pe_ratio",
    "dividend_yield",
    "beta",
    "week52_high_distance",
    "week52_low_distance",
}


def _resp(
    data: Any,
    sources: list[SourceRef],
    warnings: list[str] | None = None,
    pagination: Pagination | None = None,
) -> ToolResponse[Any]:
    return ToolResponse(
        data=data,
        sources=sources,
        warnings=[WarningItem(code="WARN", message=w) for w in (warnings or [])],
        pagination=pagination,
    )


class MarketService:
    def __init__(
        self,
        settings: Settings,
        router: ProviderRouter,
        cache: Cache,
    ) -> None:
        self._s = settings
        self._router = router
        self._cache = cache

    # ------------------------------------------------------------ helpers

    async def _cached(
        self, namespace: str, params: dict[str, Any], ttl: float, fetch: Any
    ) -> tuple[Any, bool]:
        key = cache_key(namespace, params)
        hit = await self._cache.get(key)
        if hit is not None:
            return hit, True
        result = await fetch()
        await self._cache.set(key, result, ttl)
        return result, False

    async def _quote_fresh(
        self,
        instrument_id: str,
        require_real_time: bool,
        max_age_seconds: int | None,
        allow_stale: bool = False,
    ) -> tuple[Quote, SourceRef, list[str]]:
        warnings: list[str] = []
        key = cache_key("quote", {"id": instrument_id})
        try:
            result = await self._router.call(
                "quote", lambda p: p.get_quote(instrument_id), instrument_id
            )
            quote = evaluate_freshness(
                result.data,
                self._s,
                require_real_time,
                max_age_seconds,
                warnings=warnings,
            )
            # cache the quote payload for allow_stale fallback
            await self._cache.set(
                key, quote.model_dump(mode="json"), self._s.market_ttl_quote_seconds
            )
            return quote, result.source, warnings
        except AppError as err:
            if allow_stale and err.code in (
                ErrorCode.UPSTREAM_UNAVAILABLE,
                ErrorCode.RATE_LIMITED,
            ):
                cached = await self._cache.get_stale(key)
                if cached is not None:
                    warnings.append(
                        "STALE_FALLBACK: returning previously cached quote "
                        f"after upstream failure ({err.code})"
                    )
                    quote = Quote.model_validate(cached)
                    quote.freshness_status = "stale"
                    return quote, SourceRef(provider=quote.provider), warnings
            raise

    async def _fetch_bars(
        self,
        instrument_id: str,
        interval: str,
        start: datetime,
        end: datetime,
        adjustment: str,
        max_bars: int,
    ) -> tuple[list[Bar], str | None, str | None, list[SourceRef], list[str], bool]:
        """Fetch bars, paging by date windows when the provider truncates."""
        sources: list[SourceRef] = []
        warnings: list[str] = []
        bars: list[Bar] = []
        tz_name: str | None = None
        currency: str | None = None
        truncated = False
        windows = 0
        while True:
            windows += 1
            result = await self._router.call(
                "bars",
                lambda p, end=end: p.get_bars(
                    instrument_id,
                    interval,
                    start,
                    end,
                    adjustment,
                    outputsize=min(TD_PROVIDER_MAX_BARS, max_bars),
                ),
                instrument_id,
            )
            sources.append(result.source)
            data = result.data
            tz_name = tz_name or data.exchange_timezone
            currency = currency or data.currency
            bars = data.bars + bars
            if len(data.bars) < min(TD_PROVIDER_MAX_BARS, max_bars):
                break  # provider returned everything in range
            earliest = min(b.start_at for b in data.bars)
            if earliest <= start:
                break
            # more history exists: page backward by date window
            if windows >= 4 or len(bars) >= max_bars:
                truncated = len(bars) >= max_bars
                break
            end = earliest - timedelta(seconds=1)
        bars = bars[-max_bars:]
        return bars, tz_name, currency, sources, warnings, truncated

    # ------------------------------------------------------------ tools

    async def search_assets(
        self,
        query: str,
        asset_types: list[str] | None,
        exchange_mic: str | None,
        limit: int,
        cursor: str | None,
    ) -> ToolResponse[SearchData]:
        if not query.strip():
            raise AppError(ErrorCode.INVALID_INPUT, "query must not be empty")
        fp = {"q": query, "at": asset_types, "mic": exchange_mic}
        offset = parse_cursor(cursor, fp) if cursor else 0

        # fetch up to 120 (provider max) then page locally
        async def fetch() -> dict[str, Any]:
            result = await self._router.call("search", lambda p: p.search(query, 120))
            return {
                "instruments": [i.model_dump(mode="json") for i in result.data],
                "source": result.source.model_dump(mode="json"),
                "warnings": result.warnings,
            }

        data, _hit = await self._cached(
            "search:v2",
            {"q": query},
            self._s.market_ttl_catalog_seconds,
            fetch,
        )
        instruments = [Instrument.model_validate(i) for i in data["instruments"]]
        if asset_types:
            wanted = {a.lower() for a in asset_types}
            instruments = [i for i in instruments if i.asset_type in wanted]
        if exchange_mic:
            instruments = [i for i in instruments if i.exchange_mic.upper() == exchange_mic.upper()]
        # ambiguity: same symbol or same name across multiple MICs/currencies
        groups: dict[str, list[Instrument]] = {}
        for i in instruments:
            groups.setdefault(i.symbol.upper(), []).append(i)
            groups.setdefault(f"name:{i.name.upper()}", []).append(i)
        ambiguous_keys = {k for k, v in groups.items() if len({x.instrument_id for x in v}) > 1}
        ambiguous_mics = sorted({x.exchange_mic for k in ambiguous_keys for x in groups[k]})
        for i in instruments:
            if i.symbol.upper() in ambiguous_keys or f"name:{i.name.upper()}" in ambiguous_keys:
                i.ambiguous = True
                i.ambiguity_groups = ambiguous_mics
        page = instruments[offset : offset + limit]
        has_more = offset + limit < len(instruments)
        return _resp(
            SearchData(
                instruments=page,
                ambiguous_count=sum(1 for i in page if i.ambiguous),
                ambiguity_groups=ambiguous_mics,
            ),
            [SourceRef.model_validate(data["source"])],
            data["warnings"],
            Pagination(
                next_cursor=make_cursor(offset + limit, fp) if has_more else None,
                limit=limit,
                returned=len(page),
                has_more=has_more,
                total=len(instruments),
            ),
        )

    async def get_data_coverage(self, instrument_ids: list[str]) -> ToolResponse[CoverageData]:
        sources: list[SourceRef] = []
        coverages: list[DataCoverage] = []
        for iid_str in instrument_ids:
            iid = parse_instrument_id(iid_str)
            providers = self._router.candidates("quote", iid_str)
            caps: list[str] = []
            entitlement = "unknown"
            history_start = None
            provider_name = "none"
            for p in providers:
                provider_name = p.name
                c = p.capabilities
                caps = [
                    name
                    for name in (
                        "search",
                        "quote",
                        "bars",
                        "fx_current",
                        "fx_historical",
                        "dividends",
                        "splits",
                        "fundamentals_current",
                        "fundamentals_point_in_time",
                        "statements",
                        "statements_point_in_time",
                        "earnings_calendar",
                        "recommendations",
                        "market_state",
                        "earliest_timestamp",
                    )
                    if getattr(c, name)
                ]
                ent = self._router.registry.status_for(p.name, iid_str)
                if ent != "unknown":
                    entitlement = ent
                if p.capabilities.earliest_timestamp:
                    try:
                        r = await p.get_earliest_timestamp(iid_str, "1d")
                        history_start = r.data or None
                        sources.append(r.source)
                    except AppError:
                        history_start = None
                break
            mode, _ = declared_data_mode(self._s, iid.mic)
            coverages.append(
                DataCoverage(
                    provider=provider_name,
                    instrument_id=iid_str,
                    capabilities=caps,
                    data_mode=mode,
                    history_start=history_start,
                    entitlement_status=entitlement,  # type: ignore[arg-type]
                )
            )
        return _resp(CoverageData(coverage=coverages), sources)

    async def get_quote(
        self,
        instrument_id: str,
        require_real_time: bool,
        max_age_seconds: int | None,
        session: str | None,
        allow_stale: bool,
    ) -> ToolResponse[QuoteData]:
        parse_instrument_id(instrument_id)
        quote, source, warnings = await self._quote_fresh(
            instrument_id, require_real_time, max_age_seconds, allow_stale
        )
        if session:
            quote.session = session
        return _resp(QuoteData(quote=quote), [source], warnings)

    async def get_quotes(
        self,
        instrument_ids: list[str],
        require_real_time: bool,
        max_age_seconds: int | None,
    ) -> ToolResponse[QuotesData]:
        if len(instrument_ids) > self._s.market_get_quotes_max:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                f"get_quotes accepts at most {self._s.market_get_quotes_max} instrument_ids",
            )
        quotes: list[Quote] = []
        errors: list[ItemError] = []
        sources: list[SourceRef] = []
        warnings: list[str] = []
        for iid in instrument_ids:
            try:
                quote, source, w = await self._quote_fresh(iid, require_real_time, max_age_seconds)
                quotes.append(quote)
                sources.append(source)
                warnings.extend(w)
            except AppError as err:
                errors.append(ItemError(instrument_id=iid, code=str(err.code), message=err.message))
        resp = _resp(QuotesData(quotes=quotes, errors=errors), sources, warnings)
        if errors:
            resp.status = "partial"
        return resp

    async def get_historical_prices(
        self,
        instrument_id: str,
        start: date,
        end: date,
        interval: str,
        adjustment: str,
        limit: int,
        cursor: str | None,
    ) -> ToolResponse[BarsData]:
        iid = parse_instrument_id(instrument_id)
        if end < start:
            raise AppError(ErrorCode.INVALID_INPUT, "end must be >= start")
        if adjustment == "total_return":
            # Twelve Data adjust=all adjusts for splits AND dividends — verified
            # in docs (adjust: all|splits|dividends|none).
            pass
        fp = {"id": instrument_id, "s": str(start), "e": str(end), "i": interval, "a": adjustment}
        offset = parse_cursor(cursor, fp) if cursor else 0
        start_dt = datetime.combine(start, datetime.min.time(), tzinfo=UTC)
        end_dt = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
        bars, tz_name, currency, sources, warnings, truncated = await self._fetch_bars(
            instrument_id,
            interval,
            start_dt,
            end_dt,
            adjustment,
            self._s.market_max_bars_per_page * 5,
        )
        bars, w2 = validate_bars(bars)
        warnings.extend(w2)
        tz = exchange_tz(iid.mic, tz_name)
        mark_finality(bars, interval, tz, datetime.now(UTC))
        gaps = detect_gaps(bars, interval, tz)
        page = bars[offset : offset + limit]
        has_more = offset + limit < len(bars)
        return _resp(
            BarsData(
                instrument_id=instrument_id,
                interval=interval,
                adjustment=adjustment,
                currency=currency,
                bars=page,
                possible_gaps=gaps,
                possible_gaps_note=("missing weekdays; may be holidays/halts" if gaps else None),
                truncated_by_provider=truncated,
            ),
            sources,
            warnings,
            Pagination(
                next_cursor=make_cursor(offset + limit, fp) if has_more else None,
                limit=limit,
                returned=len(page),
                has_more=has_more,
                total=len(bars),
            ),
        )

    async def get_fx_rate(self, base: str, quote: str, at: date | None) -> ToolResponse[FxRateData]:
        base, quote = base.upper(), quote.upper()
        if base == quote:
            raise AppError(ErrorCode.INVALID_INPUT, "base and quote must differ")
        warnings: list[str] = []
        if at is None:
            result = await self._router.call("fx_current", lambda p: p.get_fx_current(base, quote))
            mode: Any = "unknown"
            return _resp(
                FxRateData(
                    base=base,
                    quote=quote,
                    rate=result.data.rate,
                    at=result.data.at,
                    price_type="last_trade",
                    data_mode=mode,
                    provider=result.source.provider,
                ),
                [result.source],
            )
        result = await self._router.call(
            "fx_historical", lambda p: p.get_fx_historical(base, quote, at)
        )
        warnings.extend(result.warnings)
        return _resp(
            FxRateData(
                base=base,
                quote=quote,
                rate=result.data.rate,
                at=result.data.at,
                price_type="reference_rate",
                data_mode="end_of_day",
                provider=result.source.provider,
                note="ECB daily reference rate; not an executable quote",
            ),
            [result.source],
            warnings,
        )

    async def get_technical_indicators(
        self,
        instrument_id: str,
        start: date,
        end: date,
        interval: str,
        indicators: list[IndicatorInput],
        adjustment: str,
    ) -> ToolResponse[IndicatorsData]:
        if len(indicators) > 10:
            raise AppError(ErrorCode.INVALID_INPUT, "at most 10 indicators per call")
        parse_instrument_id(instrument_id)
        longest = max(indicator_lookback(i) for i in indicators)
        # extend the fetch window for warm-up (calendar days -> rough bars)
        cal_per_bar = {"1m": 1, "5m": 1, "15m": 1, "1h": 1, "1d": 1, "1w": 7, "1mo": 31}
        warm_days = int(longest * cal_per_bar[interval] * 1.6) + 10
        start_dt = datetime.combine(
            start - timedelta(days=warm_days), datetime.min.time(), tzinfo=UTC
        )
        end_dt = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
        bars, _, _, sources, warnings, _ = await self._fetch_bars(
            instrument_id,
            interval,
            start_dt,
            end_dt,
            adjustment,
            self._s.market_max_bars_per_page * 5,
        )
        bars, w2 = validate_bars(bars)
        warnings.extend(w2)
        closes = [float(b.close) for b in bars]
        highs = [float(b.high) for b in bars]
        lows = [float(b.low) for b in bars]
        in_range = [(i, b) for i, b in enumerate(bars) if start <= b.start_at.date() <= end]
        results: list[IndicatorResult] = []
        for ind in indicators:
            series = compute(ind, closes, highs, lows, interval)
            points: list[IndicatorPoint] = []
            insufficient = False
            for i, bar in in_range:
                values = {name: vals[i] for name, vals in series.items()}
                if all(v is None for v in values.values()):
                    insufficient = True
                points.append(IndicatorPoint(at=bar.start_at, values=values))
            if points and all(all(v is None for v in p.values.values()) for p in points):
                insufficient = True
                warnings.append(
                    f"{ind.type}: insufficient warm-up data before {start}; values are null"
                )
            results.append(
                IndicatorResult(
                    name=ind.type,
                    parameters=ind.model_dump(exclude={"type"}),
                    points=points,
                    insufficient_warmup=insufficient,
                )
            )
        return _resp(
            IndicatorsData(
                instrument_id=instrument_id,
                interval=interval,
                adjustment=adjustment,
                start=start,
                end=end,
                indicators=results,
            ),
            sources,
            warnings,
        )

    async def get_market_overview(
        self, region: str | None, benchmark_ids: list[str] | None
    ) -> ToolResponse[OverviewData]:
        region = (region or "us").lower()
        if benchmark_ids is not None:
            ids = benchmark_ids
        elif region in ("us", "usa"):
            ids = list(self._s.market_overview_benchmarks_us)
        else:
            ids = list(self._s.market_overview_benchmarks_eu)
        benchmarks: list[BenchmarkQuote] = []
        errors: list[ItemError] = []
        sources: list[SourceRef] = []
        for iid in ids[:20]:
            try:
                quote, source, _ = await self._quote_fresh(iid, False, None)
                sources.append(source)
                benchmarks.append(
                    BenchmarkQuote(
                        instrument_id=iid,
                        last=quote.last,
                        change_pct=quote.change_pct,
                        currency=quote.currency,
                        market_state=quote.market_state,
                        provider=quote.provider,
                        as_of=quote.as_of,
                    )
                )
            except AppError as err:
                errors.append(ItemError(instrument_id=iid, code=str(err.code), message=err.message))
        states: list[ExchangeState] = []
        try:
            result = await self._router.call("market_state", lambda p: p.get_market_state())
            sources.append(result.source)
            states = [
                ExchangeState(
                    name=s.name,
                    mic=s.mic,
                    country=s.country,
                    is_open=s.is_open,
                    time_to_open=s.time_to_open,
                    time_to_close=s.time_to_close,
                )
                for s in result.data
            ]
        except AppError as err:
            errors.append(ItemError(instrument_id="", code=str(err.code), message=err.message))
        resp = _resp(
            OverviewData(
                region=region,
                benchmarks=benchmarks,
                benchmark_errors=errors,
                market_states=states,
            ),
            sources,
        )
        if errors:
            resp.status = "partial"
        return resp

    async def get_fundamentals(
        self, instrument_id: str, as_of: date | None, period: str | None
    ) -> ToolResponse[FundamentalsData]:
        parse_instrument_id(instrument_id)
        if as_of is not None:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                "Historical fundamentals are not point-in-time: configured "
                "providers expose current fundamentals only. Rejected to avoid "
                "presenting current data as historical. For point-in-time "
                "financial facts (US issuers) use market_get_financial_statements.",
            )
        result = await self._router.call(
            "fundamentals_current", lambda p: p.get_fundamentals(instrument_id), instrument_id
        )
        f = result.data
        return _resp(
            FundamentalsData(
                instrument_id=instrument_id,
                provider=result.source.provider,
                market_cap=f.market_cap,
                currency=f.currency,
                pe_trailing=f.pe_trailing,
                pe_forward=f.pe_forward,
                price_to_sales=f.price_to_sales,
                price_to_book=f.price_to_book,
                enterprise_to_ebitda=f.enterprise_to_ebitda,
                dividend_yield=f.dividend_yield,
                beta=f.beta,
                shares_outstanding=f.shares_outstanding,
                week52_high=f.week52_high,
                week52_low=f.week52_low,
                eps_ttm=f.eps_ttm,
                point_in_time=False,
            ),
            [result.source],
        )

    async def get_financial_statements(
        self,
        instrument_id: str,
        statement_type: str,
        frequency: str,
        periods: int | None,
        as_of: date | None,
    ) -> ToolResponse[StatementsData]:
        iid = parse_instrument_id(instrument_id)
        warnings: list[str] = []
        pit = as_of is not None
        if as_of is not None:
            # point-in-time only possible via SEC EDGAR (US issuers)
            if iid.country != "US" or "sec_edgar" not in {
                p.name for p in self._router.candidates("statements")
            }:
                raise AppError(
                    ErrorCode.INVALID_INPUT,
                    "Point-in-time statements are only available for US issuers "
                    "via SEC EDGAR; configure MARKET_SEC_USER_AGENT",
                )
            provider = next(p for p in self._router.providers if p.name == "sec_edgar")
            result = await provider.get_statements(instrument_id, statement_type, frequency, as_of)
        else:
            result = await self._router.call(
                "statements",
                lambda p: p.get_statements(instrument_id, statement_type, frequency, None),
                instrument_id,
            )
            if result.source.provider == "twelvedata":
                warnings.append(
                    "Twelve Data statements are NOT point-in-time; figures may "
                    "reflect restatements. US issuers with SEC EDGAR configured "
                    "get filing-date-aware facts."
                )
        facts = result.data
        if periods is not None:
            facts = facts[:periods]
        return _resp(
            StatementsData(
                instrument_id=instrument_id,
                statement_type=statement_type,
                frequency=frequency,
                point_in_time=pit,
                as_of=as_of,
                facts=facts,
            ),
            [result.source],
            warnings,
        )

    async def get_corporate_actions(
        self,
        instrument_id: str,
        start: date,
        end: date,
        types: Sequence[str] | None,
    ) -> ToolResponse[CorporateActionsData]:
        parse_instrument_id(instrument_id)
        actions: list[CorporateAction] = []
        sources: list[SourceRef] = []
        wanted = set(types or ["dividend", "split"])
        if "dividend" in wanted:
            r = await self._router.call(
                "dividends", lambda p: p.get_dividends(instrument_id, start, end), instrument_id
            )
            actions.extend(r.data)
            sources.append(r.source)
        if "split" in wanted:
            r = await self._router.call(
                "splits", lambda p: p.get_splits(instrument_id, start, end), instrument_id
            )
            actions.extend(r.data)
            sources.append(r.source)
        actions.sort(key=lambda a: a.ex_date or date.min)
        return _resp(
            CorporateActionsData(
                instrument_id=instrument_id, start=start, end=end, actions=actions
            ),
            sources,
        )

    async def get_dividends(
        self, instrument_id: str, start: date, end: date
    ) -> ToolResponse[DividendsData]:
        parse_instrument_id(instrument_id)
        result = await self._router.call(
            "dividends", lambda p: p.get_dividends(instrument_id, start, end), instrument_id
        )
        divs = [
            DividendItem(ex_date=a.ex_date, amount=a.amount, currency=a.currency)  # type: ignore[arg-type]
            for a in result.data
            if a.ex_date is not None
        ]
        divs.sort(key=lambda d: d.ex_date)
        frequency = None
        if len(divs) >= 2:
            intervals = [(b.ex_date - a.ex_date).days for a, b in itertools.pairwise(divs)]
            median = sorted(intervals)[len(intervals) // 2]
            frequency = (
                "weekly"
                if median <= 10
                else "monthly"
                if median <= 45
                else "quarterly"
                if median <= 100
                else "semi_annual"
                if median <= 200
                else "annual"
            )
        return _resp(
            DividendsData(
                instrument_id=instrument_id,
                dividends=divs,
                observed_frequency=frequency,
                currency=divs[0].currency if divs else None,
            ),
            [result.source],
        )

    async def get_earnings_calendar(
        self,
        start: date,
        end: date,
        instrument_ids: list[str] | None,
        limit: int,
        cursor: str | None,
    ) -> ToolResponse[EarningsData]:
        fp = {"s": str(start), "e": str(end), "ids": instrument_ids}
        offset = parse_cursor(cursor, fp) if cursor else 0
        symbols = (
            [parse_instrument_id(i).symbol for i in instrument_ids] if instrument_ids else None
        )
        result = await self._router.call(
            "earnings_calendar",
            lambda p: p.get_earnings_calendar(start, end, symbols),
            preferred=["finnhub"],  # Finnhub is primary for earnings calendar
        )
        events = [
            EarningsEventItem(
                symbol=e.symbol,
                instrument_id=(
                    next((i for i in (instrument_ids or []) if i.split(":")[1] == e.symbol), None)
                ),
                date=e.date,
                hour=e.hour,
                eps_estimate=e.eps_estimate,
                eps_actual=e.eps_actual,
                revenue_estimate=e.revenue_estimate,
                revenue_actual=e.revenue_actual,
                confirmed=e.confirmed,
            )
            for e in sorted(result.data, key=lambda e: (e.date, e.symbol))
        ]
        page = events[offset : offset + limit]
        has_more = offset + limit < len(events)
        return _resp(
            EarningsData(start=start, end=end, events=page),
            [result.source],
            pagination=Pagination(
                next_cursor=make_cursor(offset + limit, fp) if has_more else None,
                limit=limit,
                returned=len(page),
                has_more=has_more,
                total=len(events),
            ),
        )

    async def get_analyst_estimates(
        self, instrument_id: str, as_of: date | None, period: str | None
    ) -> ToolResponse[EstimatesData]:
        parse_instrument_id(instrument_id)
        result = await self._router.call(
            "recommendations",
            lambda p: p.get_recommendations(instrument_id, as_of),
            instrument_id,
            preferred=["finnhub"],
        )
        periods = [
            EstimatePeriod(
                period=r.period,
                strong_buy=r.strong_buy,
                buy=r.buy,
                hold=r.hold,
                sell=r.sell,
                strong_sell=r.strong_sell,
                sample_size=sum(
                    v for v in (r.strong_buy, r.buy, r.hold, r.sell, r.strong_sell) if v is not None
                ),
            )
            for r in result.data
        ]
        return _resp(
            EstimatesData(
                instrument_id=instrument_id,
                provider=result.source.provider,
                periods=periods,
                note=(
                    "Analyst recommendation counts per period (sample size = "
                    "total counts). No price targets are fabricated; the "
                    "provider does not supply them."
                ),
            ),
            [result.source],
        )

    async def screen_stocks(
        self,
        universe: list[str],
        filters: list[dict[str, Any]],
        sort: str | None,
        limit: int,
        cursor: str | None,
    ) -> ToolResponse[ScreenData]:
        if len(universe) > self._s.market_screen_max_universe:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                f"universe exceeds MARKET_SCREEN_MAX_UNIVERSE={self._s.market_screen_max_universe}",
            )
        if len(filters) > 10:
            raise AppError(ErrorCode.INVALID_INPUT, "at most 10 filters")
        for f in filters:
            if f["field"] not in SCREEN_FIELDS:
                raise AppError(
                    ErrorCode.INVALID_INPUT,
                    f"filter field {f['field']!r} not in allowlist {sorted(SCREEN_FIELDS)}",
                )
        fp = {"u": universe, "f": filters, "sort": sort}
        offset = parse_cursor(cursor, fp) if cursor else 0

        missing: list[str] = []
        rows: list[tuple[str, dict[str, float | None]]] = []
        sources: list[SourceRef] = []
        need_fundamentals = any(
            f["field"] in {"market_cap", "pe_ratio", "dividend_yield", "beta"} for f in filters
        )
        for iid in universe:
            fields: dict[str, float | None] = dict.fromkeys(SCREEN_FIELDS)
            try:
                quote, source, _ = await self._quote_fresh(iid, False, None)
                sources.append(source)
                fields["price"] = float(quote.last) if quote.last is not None else None
                fields["change_pct"] = quote.change_pct
                fields["volume"] = float(quote.volume) if quote.volume is not None else None
                if need_fundamentals or any(
                    f["field"] in {"week52_high_distance", "week52_low_distance"} for f in filters
                ):
                    try:
                        fr = await self._router.call(
                            "fundamentals_current",
                            lambda p, iid=iid: p.get_fundamentals(iid),
                            iid,
                        )
                        sources.append(fr.source)
                        fdata = fr.data
                        fields["market_cap"] = float(fdata.market_cap) if fdata.market_cap else None
                        fields["pe_ratio"] = fdata.pe_trailing
                        fields["dividend_yield"] = fdata.dividend_yield
                        fields["beta"] = fdata.beta
                        last = fields["price"]
                        fields["week52_high_distance"] = (
                            last / float(fdata.week52_high) - 1.0
                            if last and fdata.week52_high
                            else None
                        )
                        fields["week52_low_distance"] = (
                            last / float(fdata.week52_low) - 1.0
                            if last and fdata.week52_low
                            else None
                        )
                    except AppError:
                        pass  # instrument stays with null fundamentals
            except AppError:
                missing.append(iid)
                continue
            needed = {f["field"] for f in filters}
            if all(fields.get(n) is not None for n in needed):
                rows.append((iid, fields))
            else:
                missing.append(iid)

        def passes(fields: dict[str, float | None], f: dict[str, Any]) -> bool:
            v = fields[f["field"]]
            if v is None:
                return False
            op = f["op"]
            if op == "gt":
                return v > f["value"]
            if op == "gte":
                return v >= f["value"]
            if op == "lt":
                return v < f["value"]
            if op == "lte":
                return v <= f["value"]
            if op == "eq":
                return v == f["value"]
            lo, hi = f["value"]
            return lo <= v <= hi

        matches = [(iid, fields) for iid, fields in rows if all(passes(fields, f) for f in filters)]
        if sort:
            key = sort.lstrip("-")
            matches.sort(
                key=lambda t: (t[1].get(key) is None, t[1].get(key) or 0.0),
                reverse=not sort.startswith("-"),
            )
        page = matches[offset : offset + limit]
        has_more = offset + limit < len(matches)
        return _resp(
            ScreenData(
                matches=[ScreenItem(instrument_id=i, fields=f) for i, f in page],
                universe_coverage=UniverseCoverage(
                    requested=len(universe),
                    evaluated=len(rows),
                    missing_data=missing,
                ),
                note=(
                    "Only the supplied universe was screened; no claim about "
                    "the whole market. Instruments with unavailable filter "
                    "fields are reported under missing_data, not excluded "
                    "silently."
                ),
            ),
            sources,
            pagination=Pagination(
                next_cursor=make_cursor(offset + limit, fp) if has_more else None,
                limit=limit,
                returned=len(page),
                has_more=has_more,
                total=len(matches),
            ),
        )

    async def compare_assets(
        self,
        instrument_ids: list[str],
        start: date,
        end: date,
        base_currency: str,
        benchmark_id: str | None,
    ) -> ToolResponse[CompareData]:
        if len(instrument_ids) < 2:
            raise AppError(ErrorCode.INVALID_INPUT, "compare_assets needs >= 2 instrument_ids")
        warnings: list[str] = []
        sources: list[SourceRef] = []
        adjustment = "split_adjusted"

        async def closes_for(iid_str: str) -> tuple[dict[date, float], str]:
            parse_instrument_id(iid_str)
            bars, _, currency, srcs, w, _ = await self._fetch_bars(
                iid_str,
                "1d",
                datetime.combine(start, datetime.min.time(), tzinfo=UTC),
                datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=UTC),
                adjustment,
                self._s.market_max_bars_per_page * 5,
            )
            bars, w2 = validate_bars(bars)
            warnings.extend(w + w2)
            sources.extend(srcs)
            series = {b.start_at.date(): float(b.close) for b in bars}
            return series, currency or "USD"

        per_asset: dict[str, tuple[dict[date, float], str]] = {}
        for iid in instrument_ids + ([benchmark_id] if benchmark_id else []):
            assert iid is not None
            per_asset[iid] = await closes_for(iid)

        common = set.intersection(*[set(s[0]) for s in per_asset.values()])
        if len(common) < 2:
            raise AppError(
                ErrorCode.INSUFFICIENT_DATA,
                "No common trading dates across the requested instruments",
            )
        dates = sorted(common)

        # FX to base via ECB daily reference rates
        fx_series: dict[str, dict[date, Decimal]] = {}
        from market_intelligence.providers.ecb import EcbProvider

        ecb = next((p for p in self._router.providers if isinstance(p, EcbProvider)), None)
        currencies = {c for _, c in per_asset.values()}
        for ccy in currencies - {base_currency}:
            if ecb is None:
                raise AppError(
                    ErrorCode.DATA_NOT_ENTITLED,
                    "Multi-currency comparison requires the ECB provider (MARKET_ECB_ENABLED)",
                )
            series, url = await ecb.get_fx_series(ccy, start - timedelta(days=5), end)
            sources.append(SourceRef(provider="ecb", source_url=url))
            fx_series[ccy] = series
        if base_currency != "EUR":
            series, url = await ecb.get_fx_series(base_currency, start - timedelta(days=5), end)  # type: ignore[union-attr]
            sources.append(SourceRef(provider="ecb", source_url=url))
            fx_series[base_currency] = series

        def fx_on(ccy: str, d: date) -> Decimal | None:
            """Units of base_currency per 1 unit of ccy on date d.

            EXR[x] = units of x per 1 EUR, so price_in_base =
            price_ccy * EXR[base] / EXR[ccy] (EUR triangulation; last
            published rate <= d)."""
            if ccy == base_currency:
                return Decimal(1)
            e_ccy = _last_before(fx_series.get(ccy, {}), d)
            if e_ccy is None:
                return None
            e_base = (
                Decimal(1)
                if base_currency == "EUR"
                else _last_before(fx_series.get(base_currency, {}), d)
            )
            if e_base is None:
                return None
            return e_base / e_ccy

        def asset_returns(iid: str) -> list[float]:
            series, ccy = per_asset[iid]
            prices = []
            for d in dates:
                rate = fx_on(ccy, d)
                prices.append(series[d] * float(rate) if rate is not None else None)
            rets = []
            for prev, cur in itertools.pairwise(prices):
                rets.append(cur / prev - 1.0 if prev and cur is not None else 0.0)
            return rets

        bench_rets = asset_returns(benchmark_id) if benchmark_id else None
        assets: list[AssetMetrics] = []
        for iid in instrument_ids:
            series, ccy = per_asset[iid]
            rets = asset_returns(iid)
            n = len(dates)
            total = math.prod(1 + r for r in rets) - 1.0
            years = n / 252.0
            ann = (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else None
            mean = sum(rets) / len(rets)
            var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1) if len(rets) > 1 else 0.0
            vol = math.sqrt(var * 252)
            peak, mdd = 1.0, 0.0
            equity = 1.0
            for r in rets:
                equity *= 1 + r
                peak = max(peak, equity)
                mdd = max(mdd, (peak - equity) / peak)
            corr = beta = None
            if bench_rets:
                bmean = sum(bench_rets) / len(bench_rets)
                cov = sum(
                    (a - mean) * (b - bmean) for a, b in zip(rets, bench_rets, strict=True)
                ) / (len(rets) - 1)
                bvar = sum((b - bmean) ** 2 for b in bench_rets) / (len(bench_rets) - 1)
                if bvar > 0:
                    beta = cov / bvar
                    corr = cov / math.sqrt(var * bvar) if var > 0 else None
            assets.append(
                AssetMetrics(
                    instrument_id=iid,
                    currency=ccy,
                    total_return=total,
                    annualized_return=ann,
                    annualized_vol=vol,
                    max_drawdown=mdd,
                    correlation_vs_benchmark=corr,
                    beta_vs_benchmark=beta,
                )
            )
        return _resp(
            CompareData(
                base_currency=base_currency,
                start=start,
                end=end,
                common_dates=len(dates),
                adjustment=adjustment,
                assets=assets,
                methodology=Methodology(
                    version="market-compare/1.0",
                    parameters={
                        "interval": "1d",
                        "adjustment": adjustment,
                        "fx_source": "ECB EXR daily reference rates (EUR triangulation)",
                    },
                    assumptions=[
                        "common dates = intersection of sessions; no filling",
                        "ECB reference rates are not executable quotes",
                        "returns are simple daily; vol annualized with 252",
                    ],
                ),
            ),
            sources,
            warnings,
        )


def _last_before(series: dict[date, Decimal], d: date) -> Decimal | None:
    candidates = [k for k in series if k <= d]
    return series[max(candidates)] if candidates else None
