"""Indicator engine tests against independently computed reference values."""

from __future__ import annotations

import math

from market_intelligence.services.indicators import (
    AtrInput,
    BollingerInput,
    EmaInput,
    MacdInput,
    RealizedVolInput,
    RsiInput,
    SmaInput,
    compute,
    indicator_lookback,
)


def _f(v: float | None) -> float:
    assert v is not None
    return v


def _ref_sma(vals: list[float], p: int) -> list[float | None]:
    return [sum(vals[i - p + 1 : i + 1]) / p if i >= p - 1 else None for i in range(len(vals))]


def _ref_ema(vals: list[float], p: int) -> list[float | None]:
    out: list[float | None] = [None] * len(vals)
    if len(vals) < p:
        return out
    k = 2 / (p + 1)
    e = sum(vals[:p]) / p
    out[p - 1] = e
    for i in range(p, len(vals)):
        e = vals[i] * k + e * (1 - k)
        out[i] = e
    return out


def test_sma() -> None:
    closes = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    out = compute(SmaInput(type="sma", period=3), closes)["sma"]
    assert out[:2] == [None, None]
    assert out[2:] == [2.0, 3.0, 4.0, 5.0]
    assert out == _ref_sma(closes, 3)


def test_ema_seeded_with_sma() -> None:
    closes = [22.27, 22.19, 22.08, 22.17, 22.18, 22.13, 22.23, 22.43, 22.24, 22.29]
    out = compute(EmaInput(type="ema", period=10), closes)["ema"]
    assert out[9] == sum(closes) / 10  # SMA seed at first defined point
    closes.append(22.15)
    out2 = compute(EmaInput(type="ema", period=10), closes)["ema"]
    alpha = 2 / (10 + 1)
    assert out2[10] == closes[10] * alpha + out[9] * (1 - alpha)  # type: ignore[operator]


def test_rsi_wilder() -> None:
    # First defined RSI uses simple averages; afterwards Wilder smoothing.
    closes = [
        44.34,
        44.09,
        44.15,
        43.61,
        44.33,
        44.83,
        45.10,
        45.42,
        45.84,
        46.08,
        45.89,
        46.03,
        45.61,
        46.28,
        46.28,
    ]
    out = compute(RsiInput(type="rsi", period=14), closes)["rsi"]
    # independent reference
    gains, losses = [], []
    for i in range(1, 15):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag, al = sum(gains) / 14, sum(losses) / 14
    expected = 100 - 100 / (1 + ag / al)
    assert abs(_f(out[14]) - expected) < 1e-9  # ~70.46 textbook value
    # monotonic series -> RSI 100
    up = compute(RsiInput(type="rsi", period=5), [1, 2, 3, 4, 5, 6, 7])["rsi"]
    assert up[-1] == 100.0


def test_macd_structure() -> None:
    closes = [float(100 + (i % 7)) for i in range(60)]
    out = compute(MacdInput(type="macd", fast=12, slow=26, signal=9), closes)
    macd, signal, hist = out["macd"], out["signal"], out["histogram"]
    fe, se = _ref_ema(closes, 12), _ref_ema(closes, 26)
    for i in range(len(closes)):
        if fe[i] is not None and se[i] is not None:
            assert abs(macd[i] - (fe[i] - se[i])) < 1e-9  # type: ignore[operator]
        if signal[i] is not None:
            assert abs(hist[i] - (macd[i] - signal[i])) < 1e-9  # type: ignore[operator]
    assert signal[: 26 + 9 - 2] == [None] * (26 + 9 - 2)


def test_atr_wilder() -> None:
    highs = [10.0, 11.0, 12.0, 11.5, 12.5, 13.0]
    lows = [9.0, 9.5, 10.5, 10.8, 11.5, 12.0]
    closes = [9.5, 10.5, 11.0, 11.2, 12.2, 12.8]
    out = compute(AtrInput(type="atr", period=3), closes, highs, lows)["atr"]
    trs = [highs[0] - lows[0]]
    for i in range(1, 6):
        trs.append(
            max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        )
    atr = sum(trs[1:4]) / 3
    assert abs(_f(out[3]) - atr) < 1e-9
    atr = (atr * 2 + trs[4]) / 3
    assert abs(_f(out[4]) - atr) < 1e-9


def test_bollinger_population_std() -> None:
    closes = [2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]
    out = compute(BollingerInput(type="bollinger", period=8, k=2.0), closes)
    mean = sum(closes) / 8  # 5.0
    var = sum((v - mean) ** 2 for v in closes) / 8  # population
    sd = math.sqrt(var)  # 2.0
    assert abs(_f(out["middle"][7]) - 5.0) < 1e-9
    assert abs(_f(out["upper"][7]) - (5.0 + 2 * sd)) < 1e-9
    assert abs(_f(out["lower"][7]) - (5.0 - 2 * sd)) < 1e-9


def test_realized_volatility() -> None:
    # sample std (ddof=1) of simple returns over the window, annualized by
    # sqrt(periods-per-year); constant returns -> zero volatility
    closes = [
        100.0,
        101.0,
        99.5,
        102.0,
        100.5,
        103.0,
        101.0,
        98.0,
        100.0,
        104.0,
        99.0,
        100.0,
        101.5,
        98.5,
        102.5,
        103.5,
        100.0,
        97.0,
        99.0,
        101.0,
        102.0,
    ]
    out = compute(RealizedVolInput(type="realized_volatility", period=20), closes, interval="1d")[
        "realized_volatility"
    ]
    rets = [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
    window = rets[-20:]
    mean = sum(window) / 20
    var = sum((r - mean) ** 2 for r in window) / 19
    assert abs(_f(out[20]) - math.sqrt(var * 252)) < 1e-12
    assert out[19] is None
    flat = compute(
        RealizedVolInput(type="realized_volatility", period=20),
        [100.0] * 22,
        interval="1d",
    )["realized_volatility"]
    assert flat[21] == 0.0


def test_lookback() -> None:
    assert indicator_lookback(SmaInput(type="sma", period=20)) == 20
    assert indicator_lookback(RsiInput(type="rsi", period=14)) == 15
    assert indicator_lookback(MacdInput(type="macd")) == 35
