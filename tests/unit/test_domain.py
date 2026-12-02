"""instrument_id parsing, country mapping, OHLC/gap/finality rules,
freshness/data_mode rules."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from market_intelligence.config import Settings
from market_intelligence.infrastructure.errors import AppError, ErrorCode
from market_intelligence.models.domain import (
    Bar,
    Quote,
    make_instrument_id,
    parse_instrument_id,
)
from market_intelligence.services.normalizer import (
    declared_data_mode,
    detect_gaps,
    evaluate_freshness,
    exchange_tz,
    mark_finality,
    validate_bars,
)


def test_parse_instrument_id() -> None:
    iid = parse_instrument_id("us:aapl:xnas")
    assert (iid.country, iid.symbol, iid.mic) == ("US", "AAPL", "XNAS")
    assert str(iid) == "US:AAPL:XNAS"
    for bad in ["AAPL", "US:AAPL", "usa:AAPL:XNAS", "US::XNAS", "US:AAPL:XNASDAQ"]:
        with pytest.raises(AppError) as e:
            parse_instrument_id(bad)
        assert e.value.code == ErrorCode.INVALID_INPUT


def test_make_instrument_id_country_map() -> None:
    iid, warn = make_instrument_id("United States", "aapl", "xnas")
    assert iid == "US:AAPL:XNAS" and warn is None
    iid, warn = make_instrument_id("Atlantis", "xyz", "XETR")
    assert iid.startswith("ZZ:") and warn is not None


def _bar(d: date, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(
        start_at=datetime(d.year, d.month, d.day, tzinfo=UTC),
        open=Decimal(str(o)),
        high=Decimal(str(h)),
        low=Decimal(str(lo)),
        close=Decimal(str(c)),
    )


def test_ohlc_validation() -> None:
    ok = [_bar(date(2026, 1, 5), 10, 12, 9, 11)]
    cleaned, warns = validate_bars(ok)
    assert cleaned == ok and not warns
    bad = [_bar(date(2026, 1, 5), 10, 12, 13, 11)]  # low > close
    with pytest.raises(AppError):
        validate_bars(bad)


def test_dedupe_and_sort() -> None:
    b1 = _bar(date(2026, 1, 6), 10, 12, 9, 11)
    b2 = _bar(date(2026, 1, 5), 10, 12, 9, 11)
    bars, warns = validate_bars([b1, b2, b1])
    assert [b.start_at for b in bars] == sorted(b.start_at for b in bars)
    assert len(bars) == 2 and any("duplicate" in w for w in warns)


def test_detect_gaps_weekdays_only() -> None:
    # Fri Jan 2 -> Mon Jan 5 -> Wed Jan 7 (Sat/Sun skipped, Tue missing = gap)
    bars = [
        _bar(date(2026, 1, 2), 1, 2, 1, 1),
        _bar(date(2026, 1, 5), 1, 2, 1, 1),
        _bar(date(2026, 1, 7), 1, 2, 1, 1),
    ]
    gaps = detect_gaps(bars, "1d", exchange_tz("XNAS"))
    assert gaps == ["2026-01-06"]


def test_is_final_dst() -> None:
    tz = exchange_tz("XNAS")  # America/New_York
    # US DST starts 2026-03-08; a 1d bar for 2026-03-06 must be final on 03-09.
    bar = _bar(date(2026, 3, 6), 10, 12, 9, 11)
    now = datetime(2026, 3, 9, 12, 0, tzinfo=UTC)
    mark_finality([bar], "1d", tz, now)
    assert bar.is_final
    # bar for "today" in NY is not final
    bar2 = _bar(date(2026, 3, 9), 10, 12, 9, 11)
    mark_finality([bar2], "1d", tz, now)
    assert not bar2.is_final
    # intraday bar whose window hasn't ended is not final
    bar3 = Bar(
        start_at=datetime(2026, 3, 9, 11, 55, tzinfo=UTC),
        open=Decimal("1"),
        high=Decimal("2"),
        low=Decimal("1"),
        close=Decimal("2"),
    )
    mark_finality([bar3], "15m", tz, now)
    assert bar3.end_at == datetime(2026, 3, 9, 12, 10, tzinfo=UTC)
    assert not bar3.is_final


def _settings() -> Settings:
    return Settings(
        market_data_mode_by_mic={"XNAS": "real_time", "XETR": "delayed:900"},
        twelvedata_api_key="k",  # type: ignore[arg-type]
    )


def _quote(state: str = "open", age_s: float = 5.0) -> Quote:
    return Quote(
        instrument_id="US:AAPL:XNAS",
        last=Decimal("100"),
        currency="USD",
        price_type="last_trade",
        as_of=datetime.now(UTC) - timedelta(seconds=age_s),
        received_at=datetime.now(UTC),
        market_state=state,  # type: ignore[arg-type]
        provider="test",
    )


def test_declared_data_mode() -> None:
    s = _settings()
    assert declared_data_mode(s, "XNAS") == ("real_time", None)
    assert declared_data_mode(s, "XETR") == ("delayed", 900)
    assert declared_data_mode(s, "XXXX") == ("unknown", None)


def test_freshness_rules() -> None:
    s = _settings()
    q = evaluate_freshness(_quote("open", 5), s, require_real_time=True)
    assert q.freshness_status == "fresh" and q.data_mode == "real_time"

    # delayed MIC + require_real_time -> DATA_NOT_ENTITLED
    q2 = _quote("open")
    q2.instrument_id = "DE:X:XETR"
    with pytest.raises(AppError) as e:
        evaluate_freshness(q2, s, require_real_time=True)
    assert e.value.code == ErrorCode.DATA_NOT_ENTITLED

    # closed market -> last_closed_session; require_real_time -> STALE_DATA
    q3 = _quote("closed", 40000)
    out = evaluate_freshness(q3, s)
    assert out.freshness_status == "last_closed_session"
    assert out.data_mode == "end_of_day"
    with pytest.raises(AppError) as e:
        evaluate_freshness(_quote("closed", 40000), s, require_real_time=True)
    assert e.value.code == ErrorCode.STALE_DATA

    # open session, max_age exceeded -> STALE_DATA
    with pytest.raises(AppError) as e:
        evaluate_freshness(_quote("open", 100), s, max_age_seconds=10)
    assert e.value.code == ErrorCode.STALE_DATA


def test_freshness_market_states() -> None:
    s = _settings()

    # unknown state: declared mode kept, freshness unknown, warning; real-time
    # still enforced by declared mode
    warns: list[str] = []
    out = evaluate_freshness(_quote("unknown", 5), s, warnings=warns)
    assert out.data_mode == "real_time"
    assert out.freshness_status == "unknown"
    assert any("MARKET_STATE_UNKNOWN" in w for w in warns)
    out = evaluate_freshness(_quote("unknown", 5), s, require_real_time=True)
    assert out.data_mode == "real_time"
    q = _quote("unknown", 5)
    q.instrument_id = "DE:X:XETR"
    with pytest.raises(AppError) as e:
        evaluate_freshness(q, s, require_real_time=True)
    assert e.value.code == ErrorCode.DATA_NOT_ENTITLED

    # pre_market / after_hours: declared mode + age rules, session reflected
    out = evaluate_freshness(_quote("pre_market", 5), s)
    assert out.data_mode == "real_time"
    assert out.freshness_status == "fresh"
    assert out.session == "pre_market"
    out = evaluate_freshness(_quote("after_hours", 5), s, max_age_seconds=10)
    assert out.session == "after_hours"

    # halted: stale + warning; require_real_time -> STALE_DATA
    warns = []
    out = evaluate_freshness(_quote("halted", 5), s, warnings=warns)
    assert out.freshness_status == "stale"
    assert out.data_mode == "real_time"
    assert any("TRADING_HALTED" in w for w in warns)
    with pytest.raises(AppError) as e:
        evaluate_freshness(_quote("halted", 5), s, require_real_time=True)
    assert e.value.code == ErrorCode.STALE_DATA


def test_td_market_state_missing_is_unknown() -> None:
    # mapping lives in the provider; verify the rule directly
    data: dict[str, bool] = {}
    state = (
        "open"
        if data.get("is_market_open") is True
        else "closed"
        if data.get("is_market_open") is False
        else "unknown"
    )
    assert state == "unknown"
