"""Domain model for market data (spec 2.3) and instrument ids."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from pydantic import Field

from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.models.common import Money, MoneyInput, StrictModel

AssetType = Literal["stock", "etf", "index", "fund", "forex", "crypto", "other"]
DataMode = Literal["real_time", "delayed", "end_of_day", "unknown"]
MarketState = Literal["open", "closed", "pre_market", "after_hours", "halted", "unknown"]
FreshnessStatus = Literal["fresh", "stale", "last_closed_session", "unknown"]
PriceType = Literal["last_trade", "close", "bid_ask_mid", "reference_rate", "unknown"]
Adjustment = Literal["raw", "split_adjusted", "total_return"]
Interval = Literal["1m", "5m", "15m", "1h", "1d", "1w", "1mo"]
EntitlementStatus = Literal["entitled", "not_entitled", "unknown"]

INTERVAL_MINUTES: dict[str, int | None] = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "1h": 60,
    "1d": None,
    "1w": None,
    "1mo": None,
}

# Provider country names -> ISO3166 alpha-2. Unmapped -> "ZZ" + warning.
COUNTRY_TO_ISO2: dict[str, str] = {
    "united states": "US",
    "united kingdom": "GB",
    "germany": "DE",
    "france": "FR",
    "spain": "ES",
    "italy": "IT",
    "netherlands": "NL",
    "belgium": "BE",
    "portugal": "PT",
    "ireland": "IE",
    "austria": "AT",
    "switzerland": "CH",
    "norway": "NO",
    "sweden": "SE",
    "denmark": "DK",
    "finland": "FI",
    "poland": "PL",
    "luxembourg": "LU",
    "greece": "GR",
    "czech republic": "CZ",
    "hungary": "HU",
}

# MIC -> IANA timezone (exchange session DST handled via zoneinfo).
MIC_TIMEZONES: dict[str, str] = {
    "XNYS": "America/New_York",
    "XNAS": "America/New_York",
    "XNGS": "America/New_York",
    "XARC": "America/New_York",
    "BATS": "America/New_York",
    "XCHI": "America/Chicago",
    "XLON": "Europe/London",
    "XETR": "Europe/Berlin",
    "XFRA": "Europe/Berlin",
    "XSTU": "Europe/Berlin",
    "XPAR": "Europe/Paris",
    "XAMS": "Europe/Amsterdam",
    "XMAD": "Europe/Madrid",
    "BMEX": "Europe/Madrid",
    "XMIL": "Europe/Rome",
    "XBRU": "Europe/Brussels",
    "XLIS": "Europe/Lisbon",
    "XWBO": "Europe/Vienna",
    "XSWX": "Europe/Zurich",
    "XVTX": "Europe/Zurich",
    "XOSL": "Europe/Oslo",
    "XSTO": "Europe/Stockholm",
    "XCSE": "Europe/Copenhagen",
    "XHEL": "Europe/Helsinki",
    "XWAR": "Europe/Warsaw",
    "XDUB": "Europe/Dublin",
    "XATH": "Europe/Athens",
    "XPRA": "Europe/Prague",
    "XBUD": "Europe/Budapest",
    "XLUX": "Europe/Luxembourg",
}

US_MICS = {"XNYS", "XNAS", "XNGS", "XARC", "BATS", "XCHI", "IEXG"}


@dataclass(frozen=True)
class InstrumentId:
    """Canonical id ``{ISO3166-alpha2}:{SYMBOL}:{MIC}`` e.g. ``US:AAPL:XNAS``."""

    country: str
    symbol: str
    mic: str

    def __str__(self) -> str:
        return f"{self.country}:{self.symbol}:{self.mic}"


def parse_instrument_id(raw: str) -> InstrumentId:
    parts = raw.split(":")
    if len(parts) != 3 or not all(parts):
        raise AppError(
            ErrorCode.INVALID_INPUT,
            "instrument_id must have the form {COUNTRY}:{SYMBOL}:{MIC} (e.g. US:AAPL:XNAS)",
            details={"instrument_id": raw},
        )
    country, symbol, mic = (p.strip().upper() for p in parts)
    if len(country) != 2 or not country.isalpha():
        raise AppError(ErrorCode.INVALID_INPUT, f"Invalid country code in instrument_id: {country}")
    if not mic.isalnum() or len(mic) > 5:
        raise AppError(ErrorCode.INVALID_INPUT, f"Invalid MIC in instrument_id: {mic}")
    return InstrumentId(country=country, symbol=symbol, mic=mic)


def make_instrument_id(country_name: str, symbol: str, mic: str) -> tuple[str, str | None]:
    """Build an id from a provider country name; returns (id, warning|None)."""
    iso = COUNTRY_TO_ISO2.get(country_name.strip().lower())
    warning = None
    if iso is None:
        iso = "ZZ"
        warning = f"Unmapped provider country {country_name!r}; using 'ZZ'"
    return f"{iso}:{symbol.upper()}:{mic.upper()}", warning


class Instrument(StrictModel):
    instrument_id: str
    symbol: str
    name: str
    asset_type: AssetType = "other"
    exchange_mic: str
    exchange_timezone: str | None = None
    currency: str | None = None
    isin: str | None = None
    provider_ids: dict[str, str] = Field(default_factory=dict)
    ambiguous: bool = False
    ambiguity_groups: list[str] = Field(default_factory=list)


class Quote(StrictModel):
    instrument_id: str
    last: Money | None = None
    bid: Money | None = None
    ask: Money | None = None
    currency: str | None = None
    previous_close: Money | None = None
    change: Money | None = None
    change_pct: float | None = None
    volume: int | None = None
    price_type: PriceType = "unknown"
    as_of: datetime | None = None
    received_at: datetime
    market_state: MarketState = "unknown"
    session: str | None = None
    data_mode: DataMode = "unknown"
    delay_seconds: int | None = None
    freshness_status: FreshnessStatus = "unknown"
    provider: str


class Bar(StrictModel):
    start_at: datetime
    end_at: datetime | None = None
    open: Money
    high: Money
    low: Money
    close: Money
    volume: int | None = None
    is_final: bool = True
    adjustment: Adjustment = "split_adjusted"


class FinancialFact(StrictModel):
    metric: str
    value: MoneyInput | None = None
    unit: str | None = None
    currency: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    filed_at: date | None = None
    available_at: datetime | None = None
    filing_id: str | None = None
    accounting_standard: str | None = None
    is_restated: bool = False


class CorporateAction(StrictModel):
    action_type: Literal["dividend", "split", "other"]
    ex_date: date | None = None
    effective_date: date | None = None
    payment_date: date | None = None
    ratio: float | None = None
    amount: Money | None = None
    currency: str | None = None
    announced_at: datetime | None = None


class DataCoverage(StrictModel):
    provider: str
    instrument_id: str
    capabilities: list[str] = Field(default_factory=list)
    data_mode: DataMode = "unknown"
    history_start: str | None = None
    entitlement_status: EntitlementStatus = "unknown"
