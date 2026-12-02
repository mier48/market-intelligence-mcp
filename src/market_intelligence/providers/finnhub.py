"""Finnhub adapter (secondary provider).

Docs: https://finnhub.io/docs/api. Endpoints used (see docs/data-providers.md):
/quote (US only — Finnhub non-US ticker suffixes are not mapped),
/search, /stock/metric, /calendar/earnings, /stock/recommendation.
Auth via ``X-Finnhub-Token`` header so keys never appear in URLs.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from market_intelligence.config import Settings
from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.infrastructure.http import ProviderHttp
from market_intelligence.models.common import SourceRef, sanitize_url
from market_intelligence.models.domain import (
    US_MICS,
    Instrument,
    Quote,
    make_instrument_id,
    parse_instrument_id,
)
from market_intelligence.providers.base import (
    EarningsEvent,
    Fundamentals,
    MarketDataProvider,
    ProviderCapabilities,
    ProviderResult,
    RecommendationPeriod,
)

BASE = "finnhub.io"
PATH_PREFIX = "/api/v1"

FH_TYPES = {
    "common stock": "stock",
    "etf": "etf",
    "adr": "stock",
    "public": "stock",
    "reit": "stock",
    "mlps": "stock",
}


def _dec(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return None


class FinnhubProvider(MarketDataProvider):
    name = "finnhub"
    capabilities = ProviderCapabilities(
        search=True,
        quote=True,
        quote_us_only=True,  # non-US suffixes not mapped (documented)
        fundamentals_current=True,
        earnings_calendar=True,
        recommendations=True,
    )

    def __init__(self, http: ProviderHttp, settings: Settings) -> None:
        self._http = http
        self._key = settings.finnhub_api_key.get_secret_value()

    async def _get(self, path: str, params: dict[str, Any]) -> tuple[Any, SourceRef]:
        response = await self._http.get(
            PATH_PREFIX + path, params=params, headers={"X-Finnhub-Token": self._key}
        )
        url = sanitize_url(str(response.request.url))
        return response.json(), SourceRef(provider=self.name, source_url=url)

    @staticmethod
    def _assert_us(instrument_id: str) -> None:
        iid = parse_instrument_id(instrument_id)
        if iid.mic not in US_MICS:
            raise AppError(
                ErrorCode.DATA_NOT_ENTITLED,
                f"finnhub quote/metric coverage is only mapped for US MICs, got {iid.mic}",
            )

    async def search(self, query: str, outputsize: int) -> ProviderResult[list[Instrument]]:
        data, source = await self._get("/search", {"q": query})
        instruments: list[Instrument] = []
        for item in data.get("result", [])[:outputsize]:
            symbol = str(item.get("symbol", ""))
            mic = "XNYS" if "." not in symbol else "XXXX"
            country = "United States" if "." not in symbol else ""
            iid, _warn = make_instrument_id(country, symbol, mic)
            instruments.append(
                Instrument(
                    instrument_id=iid,
                    symbol=symbol,
                    name=str(item.get("description", "")),
                    asset_type=FH_TYPES.get(  # type: ignore[arg-type]
                        str(item.get("type", "")).lower(), "other"
                    ),
                    exchange_mic=mic,
                    provider_ids={"finnhub": symbol},
                )
            )
        return ProviderResult(instruments, source)

    async def get_quote(self, instrument_id: str) -> ProviderResult[Quote]:
        self._assert_us(instrument_id)
        iid = parse_instrument_id(instrument_id)
        data, source = await self._get("/quote", {"symbol": iid.symbol})
        ts = data.get("t")
        if not data.get("c"):
            raise AppError(ErrorCode.NOT_FOUND, f"finnhub: no quote for {iid.symbol}")
        return ProviderResult(
            Quote(
                instrument_id=instrument_id,
                last=_dec(data.get("c")),
                currency="USD",
                previous_close=_dec(data.get("pc")),
                change=_dec(data.get("d")),
                change_pct=float(data["dp"]) if data.get("dp") is not None else None,
                price_type="last_trade",
                as_of=datetime.fromtimestamp(int(ts), UTC) if ts else None,
                received_at=datetime.now(UTC),
                market_state="unknown",  # finnhub quote does not report state
                session="regular",
                provider=self.name,
            ),
            source,
        )

    async def get_fundamentals(self, instrument_id: str) -> ProviderResult[Fundamentals]:
        self._assert_us(instrument_id)
        iid = parse_instrument_id(instrument_id)
        data, source = await self._get("/stock/metric", {"symbol": iid.symbol, "metric": "all"})
        m = data.get("metric", {})
        return ProviderResult(
            Fundamentals(
                market_cap=(
                    (Decimal(str(m["marketCapitalization"])) * Decimal("1000000"))
                    if m.get("marketCapitalization") is not None
                    else None
                ),
                currency="USD",
                pe_trailing=(float(m["peTTM"]) if m.get("peTTM") is not None else None),
                dividend_yield=(
                    float(m["dividendYieldIndicatedAnnual"]) / 100
                    if m.get("dividendYieldIndicatedAnnual") is not None
                    else None
                ),
                beta=float(m["beta"]) if m.get("beta") is not None else None,
                week52_high=_dec(m.get("52WeekHigh")),
                week52_low=_dec(m.get("52WeekLow")),
                eps_ttm=float(m["epsTTM"]) if m.get("epsTTM") is not None else None,
                raw=m,
            ),
            source,
        )

    async def get_earnings_calendar(
        self, start: date, end: date, symbols: list[str] | None
    ) -> ProviderResult[list[EarningsEvent]]:
        data, source = await self._get(
            "/calendar/earnings", {"from": start.isoformat(), "to": end.isoformat()}
        )
        wanted = {s.upper() for s in symbols} if symbols else None
        events = []
        for e in data.get("earningsCalendar", []):
            sym = str(e.get("symbol", ""))
            if wanted and sym.upper() not in wanted:
                continue
            events.append(
                EarningsEvent(
                    symbol=sym,
                    date=date.fromisoformat(str(e["date"])),
                    hour=e.get("hour"),
                    eps_estimate=(
                        float(e["epsEstimate"]) if e.get("epsEstimate") is not None else None
                    ),
                    eps_actual=(float(e["epsActual"]) if e.get("epsActual") is not None else None),
                    revenue_estimate=_dec(e.get("revenueEstimate")),
                    revenue_actual=_dec(e.get("revenueActual")),
                    confirmed=True,
                )
            )
        return ProviderResult(events, source)

    async def get_recommendations(
        self, instrument_id: str, as_of: date | None
    ) -> ProviderResult[list[RecommendationPeriod]]:
        self._assert_us(instrument_id)
        iid = parse_instrument_id(instrument_id)
        data, source = await self._get("/stock/recommendation", {"symbol": iid.symbol})
        periods = []
        for r in data:
            period = str(r.get("period", ""))
            if as_of is not None and period and period > as_of.isoformat():
                continue
            periods.append(
                RecommendationPeriod(
                    period=period,
                    strong_buy=int(r["strongBuy"]) if r.get("strongBuy") is not None else None,
                    buy=int(r["buy"]) if r.get("buy") is not None else None,
                    hold=int(r["hold"]) if r.get("hold") is not None else None,
                    sell=int(r["sell"]) if r.get("sell") is not None else None,
                    strong_sell=(int(r["strongSell"]) if r.get("strongSell") is not None else None),
                )
            )
        return ProviderResult(periods, source)
