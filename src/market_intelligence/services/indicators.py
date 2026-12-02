"""Local indicator engine (float math, no external TA library).

Implementations and conventions (documented in docs/tools.md):
- SMA(period): rolling mean of closes.
- EMA(period): seeded with the SMA of the first ``period`` closes.
- RSI(period=14): Wilder's smoothing (avg gain/loss with alpha=1/period).
- MACD(fast=12, slow=26, signal=9): EMA(fast)-EMA(slow), signal = EMA of macd.
- ATR(period=14): Wilder smoothing of true range.
- Bollinger(period=20, k=2): SMA +/- k * population standard deviation.
- realized_volatility(period=20): sample std of simple returns annualized by
  interval (periods per year below).
All series are aligned to the input bars; values are ``None`` where the
warm-up is insufficient — never published early.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PERIODS_PER_YEAR: dict[str, float] = {
    "1m": 252 * 390,
    "5m": 252 * 78,
    "15m": 252 * 26,
    "1h": 252 * 7,
    "1d": 252,
    "1w": 52,
    "1mo": 12,
}


class SmaInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["sma"]
    period: int = Field(ge=2, le=500)


class EmaInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["ema"]
    period: int = Field(ge=2, le=500)


class RsiInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["rsi"]
    period: int = Field(default=14, ge=2, le=200)


class MacdInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["macd"]
    fast: int = Field(default=12, ge=1, le=200)
    slow: int = Field(default=26, ge=2, le=500)
    signal: int = Field(default=9, ge=2, le=200)


class AtrInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["atr"]
    period: int = Field(default=14, ge=2, le=200)


class BollingerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["bollinger"]
    period: int = Field(default=20, ge=2, le=200)
    k: float = Field(default=2.0, gt=0, le=10)


class RealizedVolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["realized_volatility"]
    period: int = Field(default=20, ge=2, le=500)


IndicatorInput = (
    SmaInput | EmaInput | RsiInput | MacdInput | AtrInput | BollingerInput | RealizedVolInput
)


def indicator_lookback(ind: IndicatorInput) -> int:
    """Bars needed before the first defined output value."""
    if isinstance(ind, (SmaInput, EmaInput, BollingerInput)):
        return ind.period
    if isinstance(ind, (RsiInput, AtrInput)):
        return ind.period + 1
    if isinstance(ind, MacdInput):
        return ind.slow + ind.signal
    return ind.period + 1


def _sma(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    acc = sum(values[:period])
    out[period - 1] = acc / period
    for i in range(period, len(values)):
        acc += values[i] - values[i - period]
        out[i] = acc / period
    return out


def _ema(values: list[float], period: int) -> list[float | None]:
    """EMA seeded with the SMA of the first ``period`` values."""
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    k = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    out[period - 1] = ema
    for i in range(period, len(values)):
        ema = values[i] * k + ema * (1 - k)
        out[i] = ema
    return out


def _rsi(closes: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = [0.0]
    losses = [0.0]
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[1 : period + 1]) / period
    avg_loss = sum(losses[1 : period + 1]) / period
    out[period] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    for i in range(period + 1, len(closes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    return out


def _macd(
    closes: list[float], fast: int, slow: int, signal: int
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    fast_ema = _ema(closes, fast)
    slow_ema = _ema(closes, slow)
    macd: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        if fast_ema[i] is not None and slow_ema[i] is not None:
            macd[i] = fast_ema[i] - slow_ema[i]  # type: ignore[operator]
    defined = [v for v in macd if v is not None]
    signal_line: list[float | None] = [None] * len(closes)
    hist: list[float | None] = [None] * len(closes)
    if len(defined) >= signal:
        sig = _ema(defined, signal)
        first = next(i for i, v in enumerate(macd) if v is not None)
        for i, v in enumerate(sig):
            if v is not None:
                idx = first + i
                signal_line[idx] = v
                hist[idx] = macd[idx] - v  # type: ignore[operator]
    return macd, signal_line, hist


def _atr(
    highs: list[float], lows: list[float], closes: list[float], period: int
) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    trs = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        trs.append(
            max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
        )
    atr = sum(trs[1 : period + 1]) / period
    out[period] = atr
    for i in range(period + 1, len(closes)):
        atr = (atr * (period - 1) + trs[i]) / period
        out[i] = atr
    return out


def _bollinger(
    closes: list[float], period: int, k: float
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    mid = _sma(closes, period)
    upper: list[float | None] = [None] * len(closes)
    lower: list[float | None] = [None] * len(closes)
    for i in range(period - 1, len(closes)):
        window = closes[i - period + 1 : i + 1]
        mean = mid[i]
        assert mean is not None
        var = sum((v - mean) ** 2 for v in window) / period  # population std
        sd = math.sqrt(var)
        upper[i] = mean + k * sd
        lower[i] = mean - k * sd
    return mid, upper, lower


def _realized_vol(closes: list[float], period: int, interval: str) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    rets = [0.0]
    for i in range(1, len(closes)):
        rets.append(closes[i] / closes[i - 1] - 1.0 if closes[i - 1] else 0.0)
    ppy = PERIODS_PER_YEAR.get(interval, 252)
    for i in range(period, len(closes)):
        window = rets[i - period + 1 : i + 1]
        mean = sum(window) / period
        var = sum((r - mean) ** 2 for r in window) / (period - 1)  # sample std
        out[i] = math.sqrt(var * ppy)
    return out


def compute(
    ind: IndicatorInput,
    closes: list[float],
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    interval: str = "1d",
) -> dict[str, list[float | None]]:
    """Return named series aligned to ``closes`` (None during warm-up)."""
    if isinstance(ind, SmaInput):
        return {"sma": _sma(closes, ind.period)}
    if isinstance(ind, EmaInput):
        return {"ema": _ema(closes, ind.period)}
    if isinstance(ind, RsiInput):
        return {"rsi": _rsi(closes, ind.period)}
    if isinstance(ind, MacdInput):
        macd, signal, hist = _macd(closes, ind.fast, ind.slow, ind.signal)
        return {"macd": macd, "signal": signal, "histogram": hist}
    if isinstance(ind, AtrInput):
        assert highs is not None and lows is not None
        return {"atr": _atr(highs, lows, closes, ind.period)}
    if isinstance(ind, BollingerInput):
        mid, upper, lower = _bollinger(closes, ind.period, ind.k)
        return {"middle": mid, "upper": upper, "lower": lower}
    return {"realized_volatility": _realized_vol(closes, ind.period, interval)}
