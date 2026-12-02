"""Twelve Data adapter (primary provider).

Docs: https://twelvedata.com/docs. Endpoints used (see docs/data-providers.md):
/symbol_search, /quote, /time_series, /exchange_rate, /dividends, /splits,
/statistics, /profile, /income_statement, /balance_sheet, /cash_flow,
/market_state, /earliest_timestamp.

Twelve Data frequently returns HTTP 200 with {"status":"error","code":N,
"message":...}; ``_unwrap`` maps those to stable error codes. The API key is
sent as ``apikey`` query parameter per docs and stripped from source URLs.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, ClassVar

from market_intelligence.config import Settings
from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.infrastructure.http import ProviderHttp
from market_intelligence.infrastructure.metrics import PROVIDER_QUOTA
from market_intelligence.models.common import SourceRef, sanitize_url
from market_intelligence.models.domain import (
    Bar,
    CorporateAction,
    FinancialFact,
    Instrument,
    Quote,
    make_instrument_id,
    parse_instrument_id,
)
from market_intelligence.providers.base import (
    BarsResult,
    EarningsEvent,
    Fundamentals,
    FxRate,
    MarketDataProvider,
    ProviderCapabilities,
    ProviderResult,
    RawMarketState,
)

BASE = "api.twelvedata.com"

TD_INTERVALS = {
    "1m": "1min",
    "5m": "5min",
    "15m": "15min",
    "1h": "1h",
    "1d": "1day",
    "1w": "1week",
    "1mo": "1month",
}

# adjust param per docs: none | splits | dividends | all
TD_ADJUST = {
    "raw": "none",
    "split_adjusted": "splits",
    "total_return": "all",
}

TD_ASSET_TYPES = {
    "common stock": "stock",
    "preferred stock": "stock",
    "etf": "etf",
    "index": "index",
    "mutual fund": "fund",
    "digital currency": "crypto",
    "physical currency": "forex",
    "depositary receipt": "stock",
    "reit": "stock",
}


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return None


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class TwelveDataProvider(MarketDataProvider):
    name = "twelvedata"
    capabilities = ProviderCapabilities(
        search=True,
        quote=True,
        bars=True,
        fx_current=True,
        dividends=True,
        splits=True,
        fundamentals_current=True,
        statements=True,  # NOT point-in-time
        earnings_calendar=True,
        market_state=True,
        earliest_timestamp=True,
    )

    def __init__(self, http: ProviderHttp, settings: Settings) -> None:
        self._http = http
        self._key = settings.twelvedata_api_key.get_secret_value()

    # -- low level ------------------------------------------------------

    async def _get(self, path: str, params: dict[str, Any]) -> tuple[Any, SourceRef]:
        params = {**params, "apikey": self._key}
        response = await self._http.get(path, params=params)
        for header, value in response.headers.items():
            if header.lower() == "api-credits-left":
                with contextlib.suppress(ValueError):
                    PROVIDER_QUOTA.labels(provider=self.name).set(float(value))
        url = sanitize_url(str(response.request.url))
        source = SourceRef(provider=self.name, source_url=url)
        data = response.json()
        if isinstance(data, dict) and data.get("status") == "error":
            self._raise_error(data)
        return data, source

    @staticmethod
    def _raise_error(data: dict[str, Any]) -> None:
        code = data.get("code")
        message = str(data.get("message", "provider error"))
        if code == 400:
            raise AppError(ErrorCode.INVALID_INPUT, f"twelvedata: {message}")
        if code == 401:
            raise AppError(ErrorCode.UNAUTHORIZED, f"twelvedata: {message}")
        if code == 403:
            raise AppError(ErrorCode.DATA_NOT_ENTITLED, f"twelvedata: {message}")
        if code == 404:
            raise AppError(ErrorCode.NOT_FOUND, f"twelvedata: {message}")
        if code == 429:
            raise AppError(ErrorCode.RATE_LIMITED, f"twelvedata: {message}", retryable=True)
        raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, f"twelvedata: {message}", retryable=True)

    # -- API ------------------------------------------------------------

    async def search(self, query: str, outputsize: int) -> ProviderResult[list[Instrument]]:
        data, source = await self._get(
            "/symbol_search", {"symbol": query, "outputsize": outputsize}
        )
        instruments: list[Instrument] = []
        warnings: list[str] = []
        for item in data.get("data", []):
            iid, warn = make_instrument_id(
                str(item.get("country", "")), str(item["symbol"]), str(item.get("mic_code", "XXXX"))
            )
            if warn:
                warnings.append(warn)
            instruments.append(
                Instrument(
                    instrument_id=iid,
                    symbol=str(item["symbol"]),
                    name=str(item.get("instrument_name", "")),
                    asset_type=TD_ASSET_TYPES.get(  # type: ignore[arg-type]
                        str(item.get("instrument_type", "")).lower(), "other"
                    ),
                    exchange_mic=str(item.get("mic_code", "")),
                    exchange_timezone=item.get("exchange_timezone"),
                    currency=item.get("currency"),
                    provider_ids={"twelvedata": str(item["symbol"])},
                )
            )
        return ProviderResult(instruments, source, warnings)

    async def get_quote(self, instrument_id: str) -> ProviderResult[Quote]:
        iid = parse_instrument_id(instrument_id)
        data, source = await self._get("/quote", {"symbol": iid.symbol, "mic_code": iid.mic})
        ts = data.get("timestamp") or data.get("last_quote_at")
        as_of = datetime.fromtimestamp(int(ts), UTC) if ts else None
        quote = Quote(
            instrument_id=instrument_id,
            last=_dec(data.get("close")),
            currency=data.get("currency"),
            previous_close=_dec(data.get("previous_close")),
            change=_dec(data.get("change")),
            change_pct=_float(data.get("percent_change")),
            volume=int(float(data["volume"])) if data.get("volume") else None,
            price_type="last_trade",
            as_of=as_of,
            received_at=datetime.now(UTC),
            market_state=(
                "open"
                if data.get("is_market_open") is True
                else "closed"
                if data.get("is_market_open") is False
                else "unknown"
            ),
            session="regular",
            provider=self.name,
        )
        return ProviderResult(quote, source)

    async def get_bars(
        self,
        instrument_id: str,
        interval: str,
        start: datetime,
        end: datetime,
        adjustment: str,
        outputsize: int,
    ) -> ProviderResult[BarsResult]:
        iid = parse_instrument_id(instrument_id)
        td_interval = TD_INTERVALS[interval]
        params: dict[str, Any] = {
            "symbol": iid.symbol,
            "mic_code": iid.mic,
            "interval": td_interval,
            "timezone": "UTC",
            "start_date": start.strftime("%Y-%m-%d %H:%M:%S"),
            "end_date": end.strftime("%Y-%m-%d %H:%M:%S"),
            "outputsize": outputsize,
            "adjust": TD_ADJUST[adjustment],
            "order": "ASC",
        }
        data, source = await self._get("/time_series", params)
        meta = data.get("meta", {})
        bars = [
            Bar(
                start_at=datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
                if " " in v["datetime"]
                else datetime.strptime(v["datetime"], "%Y-%m-%d").replace(tzinfo=UTC),
                open=Decimal(str(v["open"])),
                high=Decimal(str(v["high"])),
                low=Decimal(str(v["low"])),
                close=Decimal(str(v["close"])),
                volume=int(float(v["volume"])) if v.get("volume") not in (None, "") else None,
                adjustment=adjustment,  # type: ignore[arg-type]
            )
            for v in data.get("values", [])
        ]
        return ProviderResult(
            BarsResult(
                bars=bars,
                exchange_timezone=meta.get("exchange_timezone"),
                currency=meta.get("currency"),
            ),
            source,
        )

    async def get_fx_current(self, base: str, quote: str) -> ProviderResult[FxRate]:
        data, source = await self._get("/exchange_rate", {"symbol": f"{base}/{quote}"})
        ts = data.get("timestamp")
        return ProviderResult(
            FxRate(
                base=base,
                quote=quote,
                rate=Decimal(str(data["rate"])),
                at=datetime.fromtimestamp(int(ts), UTC) if ts else datetime.now(UTC),
            ),
            source,
        )

    async def get_dividends(
        self, instrument_id: str, start: date, end: date
    ) -> ProviderResult[list[CorporateAction]]:
        iid = parse_instrument_id(instrument_id)
        data, source = await self._get("/dividends", {"symbol": iid.symbol, "mic_code": iid.mic})
        actions = []
        for d in data.get("dividends", []):
            ex = date.fromisoformat(str(d["ex_date"]))
            if start <= ex <= end:
                actions.append(
                    CorporateAction(
                        action_type="dividend",
                        ex_date=ex,
                        amount=_dec(d.get("amount")),
                        currency=(data.get("meta") or {}).get("currency"),
                    )
                )
        return ProviderResult(actions, source)

    async def get_splits(
        self, instrument_id: str, start: date, end: date
    ) -> ProviderResult[list[CorporateAction]]:
        iid = parse_instrument_id(instrument_id)
        data, source = await self._get("/splits", {"symbol": iid.symbol, "mic_code": iid.mic})
        actions = []
        for s in data.get("splits", []):
            ex = date.fromisoformat(str(s["date"]))
            if start <= ex <= end:
                actions.append(
                    CorporateAction(
                        action_type="split",
                        ex_date=ex,
                        effective_date=ex,
                        ratio=_float(s.get("ratio")),
                    )
                )
        return ProviderResult(actions, source)

    async def get_fundamentals(self, instrument_id: str) -> ProviderResult[Fundamentals]:
        iid = parse_instrument_id(instrument_id)
        data, source = await self._get("/statistics", {"symbol": iid.symbol, "mic_code": iid.mic})
        stats = data.get("statistics", {})
        val = stats.get("valuations_metrics", {})
        fin = stats.get("financials", {})
        income = fin.get("income_statement", {})
        stock = stats.get("stock_statistics", {})
        price = stats.get("stock_price_summary", {})
        divs = stats.get("dividends_and_splits", {})
        fund = Fundamentals(
            market_cap=_dec(val.get("market_capitalization")),
            currency=(data.get("meta") or {}).get("currency"),
            pe_trailing=_float(val.get("trailing_pe")),
            pe_forward=_float(val.get("forward_pe")),
            price_to_sales=_float(val.get("price_to_sales_ttm")),
            price_to_book=_float(val.get("price_to_book_mrq")),
            enterprise_to_ebitda=_float(val.get("enterprise_to_ebitda")),
            dividend_yield=_float(divs.get("trailing_annual_dividend_yield")),
            beta=_float(price.get("beta")),
            shares_outstanding=(
                int(float(stock["shares_outstanding"])) if stock.get("shares_outstanding") else None
            ),
            week52_high=_dec(price.get("fifty_two_week_high")),
            week52_low=_dec(price.get("fifty_two_week_low")),
            eps_ttm=_float(income.get("diluted_eps_ttm")),
            raw=stats,
        )
        return ProviderResult(fund, source)

    # Statement endpoints: flatten scalar fields of each fiscal period into
    # FinancialFacts. NOT point-in-time (docs do not expose filing dates).
    _STATEMENT_ENDPOINTS: ClassVar[dict[str, str]] = {
        "income": "/income_statement",
        "balance": "/balance_sheet",
        "cash_flow": "/cash_flow",
    }

    async def get_statements(
        self,
        instrument_id: str,
        statement_type: str,
        frequency: str,
        as_of: date | None,
    ) -> ProviderResult[list[FinancialFact]]:
        if as_of is not None:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                "twelvedata statements are not point-in-time; historical as_of is unsupported",
            )
        iid = parse_instrument_id(instrument_id)
        endpoint = self._STATEMENT_ENDPOINTS[statement_type]
        data, source = await self._get(
            endpoint,
            {
                "symbol": iid.symbol,
                "mic_code": iid.mic,
                "period": "annual" if frequency == "annual" else "quarterly",
            },
        )
        key = endpoint.lstrip("/")
        facts: list[FinancialFact] = []
        currency = (data.get("meta") or {}).get("currency")
        for row in data.get(key, []):
            fiscal_date = row.get("fiscal_date")
            period_end = date.fromisoformat(str(fiscal_date)) if fiscal_date else None
            for metric, value in row.items():
                if metric == "fiscal_date" or isinstance(value, dict):
                    continue  # nested breakdowns skipped; top-level scalars only
                dec = _dec(value)
                if dec is None:
                    continue
                facts.append(
                    FinancialFact(
                        metric=metric,
                        value=dec,
                        currency=currency,
                        period_end=period_end,
                        is_restated=False,
                    )
                )
        return ProviderResult(facts, source)

    async def get_market_state(self) -> ProviderResult[list[RawMarketState]]:
        data, source = await self._get("/market_state", {})
        states = [
            RawMarketState(
                name=str(e.get("name", "")),
                mic=e.get("code"),
                country=e.get("country"),
                is_open=bool(e.get("is_market_open")),
                time_to_open=e.get("time_to_open"),
                time_to_close=e.get("time_to_close"),
            )
            for e in (data if isinstance(data, list) else data.get("exchanges", []))
        ]
        return ProviderResult(states, source)

    async def get_earnings_calendar(
        self, start: date, end: date, symbols: list[str] | None
    ) -> ProviderResult[list[EarningsEvent]]:
        params: dict[str, Any] = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        if symbols:
            params["symbol"] = ",".join(symbols)
        data, source = await self._get("/earnings_calendar", params)
        events = []
        for e in data.get("earnings_calendar", []):
            events.append(
                EarningsEvent(
                    symbol=str(e.get("symbol", "")),
                    date=date.fromisoformat(str(e["date"])),
                    eps_estimate=_float(e.get("eps_estimate")),
                )
            )
        return ProviderResult(events, source)

    async def get_earliest_timestamp(
        self, instrument_id: str, interval: str
    ) -> ProviderResult[str]:
        iid = parse_instrument_id(instrument_id)
        data, source = await self._get(
            "/earliest_timestamp",
            {
                "symbol": iid.symbol,
                "mic_code": iid.mic,
                "interval": TD_INTERVALS[interval],
            },
        )
        return ProviderResult(str(data.get("datetime", "")), source)
