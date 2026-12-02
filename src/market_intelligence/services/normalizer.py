"""Normalization: OHLC validation, dedupe, gaps, is_final, freshness.

Rules (spec 2.7): validate OHLC (low <= open/close <= high), timestamps and
duplicates (dedupe with warning), sort ascending, report gaps (missing
weekdays for 1d as ``possible_gaps`` — they may be holidays/halts — never
fill), ``is_final=false`` when the bar's period has not ended in the
exchange timezone (zoneinfo handles DST).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.models.domain import (
    MIC_TIMEZONES,
    Bar,
    DataMode,
    Quote,
)

if TYPE_CHECKING:
    from market_intelligence.config import Settings


def exchange_tz(mic: str, fallback: str | None = None) -> ZoneInfo:
    name = MIC_TIMEZONES.get(mic.upper(), fallback or "UTC")
    return ZoneInfo(name)


def _interval_delta(interval: str) -> timedelta | None:
    return {
        "1m": timedelta(minutes=1),
        "5m": timedelta(minutes=5),
        "15m": timedelta(minutes=15),
        "1h": timedelta(hours=1),
    }.get(interval)


def mark_finality(bars: list[Bar], interval: str, tz: ZoneInfo, now: datetime) -> None:
    """Set ``is_final`` on each bar: a bar is final only if its period has
    fully ended (in the exchange timezone for day+ bars)."""
    delta = _interval_delta(interval)
    for bar in bars:
        if delta is not None:
            bar.end_at = bar.start_at + delta
            bar.is_final = bar.end_at <= now
            continue
        # 1d/1w/1mo bar start_at is UTC-midnight of the exchange's trading
        # date label; converting to the exchange tz would shift it back a day.
        local_start = bar.start_at.date()
        local_now = now.astimezone(tz).date()
        if interval == "1d":
            bar.is_final = local_start < local_now
        elif interval == "1w":
            # week bars start Monday; final when the week has ended
            week_end = local_start + timedelta(days=6)
            bar.is_final = week_end < local_now
        else:  # 1mo
            month_end_next = date(
                local_start.year + (local_start.month == 12),
                local_start.month % 12 + 1,
                1,
            )
            bar.is_final = month_end_next <= local_now


def validate_bars(bars: list[Bar]) -> tuple[list[Bar], list[str]]:
    """Validate OHLC; dedupe identical timestamps (warning), sort ascending."""
    warnings: list[str] = []
    cleaned: list[Bar] = []
    seen: set[datetime] = set()
    duplicates = 0
    for bar in bars:
        if bar.low > bar.open or bar.low > bar.close:
            raise AppError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "Provider returned bar violating low <= open/close",
            )
        if bar.high < bar.open or bar.high < bar.close:
            raise AppError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "Provider returned bar violating high >= open/close",
            )
        if bar.start_at in seen:
            duplicates += 1
            continue
        seen.add(bar.start_at)
        cleaned.append(bar)
    if duplicates:
        warnings.append(f"Dropped {duplicates} duplicate bar(s) by timestamp")
    cleaned.sort(key=lambda b: b.start_at)
    return cleaned, warnings


def detect_gaps(bars: list[Bar], interval: str, tz: ZoneInfo) -> list[str]:
    """For 1d bars report missing weekdays (may be holidays/halts)."""
    if interval != "1d" or len(bars) < 2:
        return []
    gaps: list[str] = []
    previous = bars[0].start_at.date()  # trading-date label (UTC midnight)
    for bar in bars[1:]:
        current = bar.start_at.date()
        missing = previous + timedelta(days=1)
        while missing < current:
            if missing.weekday() < 5:
                gaps.append(missing.isoformat())
            missing += timedelta(days=1)
        previous = current
    return gaps


def declared_data_mode(settings: Settings, mic: str) -> tuple[DataMode, int | None]:
    """``MARKET_DATA_MODE_BY_MIC``: ``XNAS=real_time``, ``XETR=delayed:900``.
    Never inferred from timestamps; default ``unknown``."""
    raw = settings.market_data_mode_by_mic.get(mic.upper())
    if raw is None:
        return "unknown", None
    if raw.startswith("delayed"):
        delay = None
        if ":" in raw:
            try:
                delay = int(raw.split(":", 1)[1])
            except ValueError:
                delay = None
        return "delayed", delay
    if raw in ("real_time", "end_of_day"):
        return raw, None  # type: ignore[return-value]
    return "unknown", None


def evaluate_freshness(
    quote: Quote,
    settings: Settings,
    require_real_time: bool = False,
    max_age_seconds: int | None = None,
    now: datetime | None = None,
    warnings: list[str] | None = None,
) -> Quote:
    """Apply data_mode/freshness rules; may raise DATA_NOT_ENTITLED/STALE_DATA."""
    now = now or datetime.now(UTC)
    mic = quote.instrument_id.split(":")[-1]
    mode, delay = declared_data_mode(settings, mic)
    quote.delay_seconds = delay
    warnings = warnings if warnings is not None else []

    state = quote.market_state
    if state == "closed":
        # A valid previous-session close is end_of_day even if the MIC's
        # declared intraday mode is real_time/delayed.
        quote.data_mode = "end_of_day"
        quote.freshness_status = "last_closed_session"
        if require_real_time:
            raise AppError(
                ErrorCode.STALE_DATA,
                "Market is closed; only the last session's close is available",
                retryable=True,
            )
        return quote

    quote.data_mode = mode

    if state == "halted":
        quote.freshness_status = "stale"
        warnings.append("TRADING_HALTED: trading is halted; quote may not reflect the market")
        if require_real_time:
            raise AppError(
                ErrorCode.STALE_DATA,
                "Trading is halted; no real-time quote available",
                retryable=True,
            )
        return quote

    if state == "unknown":
        warnings.append("MARKET_STATE_UNKNOWN: provider did not report the market state")
    elif state in ("pre_market", "after_hours"):
        quote.session = state

    # open / pre_market / after_hours / unknown: declared mode + age rules
    if require_real_time and mode != "real_time":
        raise AppError(
            ErrorCode.DATA_NOT_ENTITLED,
            f"Real-time data not declared for MIC {mic} (declared mode: {mode})",
        )
    age = (now - quote.as_of).total_seconds() if quote.as_of else None
    effective_age = age - delay if age is not None and delay is not None else age
    if (
        max_age_seconds is not None
        and effective_age is not None
        and effective_age > max_age_seconds
    ):
        raise AppError(
            ErrorCode.STALE_DATA,
            f"Quote age {int(age or 0)}s exceeds max_age_seconds={max_age_seconds}",
            retryable=True,
        )
    if state == "unknown":
        quote.freshness_status = "unknown"
    else:
        quote.freshness_status = "fresh" if mode != "unknown" else "unknown"
    return quote
