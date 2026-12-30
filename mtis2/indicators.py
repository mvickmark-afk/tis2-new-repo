"""Technical indicators used by MTIS2.

Implemented from first principles (no TA library dependency):
- Wilder's ATR (SMA-seeded then Wilder smoothing)
- Wilder's ADX / +DI / -DI (Wilder smoothing)
- Bollinger Bands (20, 2, population standard deviation)
- linear-interpolation percentile helper

All functions return lists aligned with the input bars; warm-up positions are
``None``.  Input series must be ordered oldest -> newest and contain closed
bars only (enforced by callers).
"""
from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple


def sma(values: Sequence[float], period: int) -> List[Optional[float]]:
    if period <= 0:
        raise ValueError("period must be positive")
    n = len(values)
    out: List[Optional[float]] = [None] * n
    if n < period:
        return out
    window = 0.0
    for i, v in enumerate(values):
        window += float(v)
        if i >= period:
            window -= float(values[i - period])
        if i >= period - 1:
            out[i] = window / period
    return out


def wilder_rma(values: Sequence[Optional[float]], period: int) -> List[Optional[float]]:
    """Wilder's running moving average (a.k.a. RMA).

    Seed at index ``period-1`` is the arithmetic mean of the first ``period``
    values; subsequent values use ``(prev*(period-1) + v) / period``.
    ``None`` inputs reset nothing but propagate ``None`` at that index.
    """
    if period <= 0:
        raise ValueError("period must be positive")
    n = len(values)
    out: List[Optional[float]] = [None] * n
    if n < period:
        return out
    seed_vals = values[:period]
    if any(v is None for v in seed_vals):
        raise ValueError("wilder_rma seed window contains None")
    out[period - 1] = sum(float(v) for v in seed_vals) / period  # type: ignore[arg-type]
    for i in range(period, n):
        v = values[i]
        prev = out[i - 1]
        if v is None or prev is None:
            continue
        out[i] = (prev * (period - 1) + float(v)) / period
    return out


def true_range(highs: Sequence[float], lows: Sequence[float],
               closes: Sequence[float]) -> List[float]:
    n = len(closes)
    if len(highs) != n or len(lows) != n:
        raise ValueError("high/low/close lengths differ")
    tr: List[float] = []
    for i in range(n):
        h, l = float(highs[i]), float(lows[i])
        if i == 0:
            tr.append(max(h - l, 0.0))
        else:
            pc = float(closes[i - 1])
            tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    return tr


def wilder_atr(highs: Sequence[float], lows: Sequence[float],
               closes: Sequence[float], period: int = 14) -> List[Optional[float]]:
    """Wilder ATR.  First value at index ``period-1`` (mean of first TRs)."""
    tr = true_range(highs, lows, closes)
    return wilder_rma(tr, period)


def wilder_adx(highs: Sequence[float], lows: Sequence[float],
               closes: Sequence[float], period: int = 14
               ) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """Return ``(adx, plus_di, minus_di)`` using Wilder's original method.

    Alignment (period P):
      * +DI / -DI first valid at index P   (P directional bars, i = 1..P)
      * ADX first valid at index 2P - 1    (mean of first P DX values)
    """
    n = len(closes)
    if len(highs) != n or len(lows) != n:
        raise ValueError("high/low/close lengths differ")
    adx: List[Optional[float]] = [None] * n
    plus_di: List[Optional[float]] = [None] * n
    minus_di: List[Optional[float]] = [None] * n
    if period <= 0:
        raise ValueError("period must be positive")
    if n <= period:
        return adx, plus_di, minus_di

    tr = [0.0] * n
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        h, l = float(highs[i]), float(lows[i])
        ph, pl = float(highs[i - 1]), float(lows[i - 1])
        pc = float(closes[i - 1])
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
        up_move = h - ph
        down_move = pl - l
        plus_dm[i] = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm[i] = down_move if (down_move > up_move and down_move > 0.0) else 0.0

    # First smoothed sums cover bars 1..period (index 1..period).
    first = period
    s_tr = sum(tr[1:first + 1])
    s_plus = sum(plus_dm[1:first + 1])
    s_minus = sum(minus_dm[1:first + 1])

    dx: List[Optional[float]] = [None] * n
    for i in range(first, n):
        if i > first:
            s_tr = s_tr - s_tr / period + tr[i]
            s_plus = s_plus - s_plus / period + plus_dm[i]
            s_minus = s_minus - s_minus / period + minus_dm[i]
        pdi = 100.0 * s_plus / s_tr if s_tr > 0 else 0.0
        mdi = 100.0 * s_minus / s_tr if s_tr > 0 else 0.0
        plus_di[i] = pdi
        minus_di[i] = mdi
        denom = pdi + mdi
        dx[i] = (100.0 * abs(pdi - mdi) / denom) if denom > 0 else 0.0

    if n >= 2 * period:
        first_adx_idx = 2 * period - 1
        dx_seed = [dx[j] for j in range(first, first_adx_idx + 1)]
        if all(v is not None for v in dx_seed):
            adx[first_adx_idx] = sum(float(v) for v in dx_seed) / period
            for i in range(first_adx_idx + 1, n):
                prev = adx[i - 1]
                cur = dx[i]
                if prev is None or cur is None:
                    continue
                adx[i] = (prev * (period - 1) + cur) / period
    return adx, plus_di, minus_di


def bollinger(closes: Sequence[float], period: int = 20, num_std: float = 2.0
              ) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """Return ``(middle, upper, lower)`` using population std (ddof=0)."""
    if period <= 0:
        raise ValueError("period must be positive")
    n = len(closes)
    middle: List[Optional[float]] = [None] * n
    upper: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n
    for i in range(period - 1, n):
        window = [float(x) for x in closes[i - period + 1:i + 1]]
        mean = sum(window) / period
        var = sum((x - mean) ** 2 for x in window) / period
        std = math.sqrt(var)
        middle[i] = mean
        upper[i] = mean + num_std * std
        lower[i] = mean - num_std * std
    return middle, upper, lower


def percentile(values: Sequence[float], pct: float) -> Optional[float]:
    """Linear-interpolation percentile (same method as numpy's default)."""
    data = sorted(float(v) for v in values)
    n = len(data)
    if n == 0:
        return None
    if n == 1:
        return data[0]
    if pct <= 0:
        return data[0]
    if pct >= 100:
        return data[-1]
    rank = (n - 1) * (pct / 100.0)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return data[lo]
    frac = rank - lo
    return data[lo] + (data[hi] - data[lo]) * frac
