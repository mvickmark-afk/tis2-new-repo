"""Shared data models for MTIS2."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, Mapping, Optional

from . import config


@dataclass(frozen=True)
class Bar:
    """One OHLC bar. ``time`` is UTC epoch seconds of the bar OPEN."""
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True)
class Signal:
    """Pure strategy signal on a closed bar.

    Level rules (resolved against the eventual fill price by ``resolve_levels``):
      * ``fixed_stop`` / ``fixed_tp``: absolute price levels.
      * otherwise ``stop_atr_mult * atr`` below/above entry for the stop and
        either ``target_rr * risk`` or ``tp_atr_mult * atr`` for the target.
    """
    strategy: str
    symbol: str
    timeframe: str
    direction: str            # "BUY" or "SELL"
    signal_bar_time: int      # UTC epoch seconds (bar open)
    signal_close_time: int    # UTC epoch seconds (bar close = decision time)
    ref_close: float
    atr: Optional[float] = None
    stop_atr_mult: Optional[float] = None
    tp_atr_mult: Optional[float] = None
    fixed_stop: Optional[float] = None
    fixed_tp: Optional[float] = None
    target_rr: Optional[float] = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        """Deterministic idempotency key (strategy, symbol, timeframe, bar, side)."""
        return (f"{self.strategy}|{self.symbol}|{self.timeframe}|"
                f"{self.signal_bar_time}|{self.direction}")


def direction_sign(direction: str) -> int:
    d = str(direction).upper()
    if d == "BUY":
        return 1
    if d == "SELL":
        return -1
    raise ValueError(f"invalid direction {direction!r}")


def resolve_levels(signal: Signal, entry_price: float) -> tuple[float, float]:
    """Return raw (stop_loss, take_profit) price levels for a fill price."""
    d = direction_sign(signal.direction)
    entry = float(entry_price)
    if signal.fixed_stop is not None:
        stop = float(signal.fixed_stop)
    else:
        if signal.atr is None or signal.stop_atr_mult is None:
            raise ValueError("signal has neither fixed_stop nor atr stop rule")
        stop = entry - d * float(signal.stop_atr_mult) * float(signal.atr)
    if signal.fixed_tp is not None:
        tp = float(signal.fixed_tp)
    elif signal.target_rr is not None:
        tp = entry + d * float(signal.target_rr) * abs(entry - stop)
    else:
        if signal.atr is None or signal.tp_atr_mult is None:
            raise ValueError("signal has neither fixed_tp nor target rule")
        tp = entry + d * float(signal.tp_atr_mult) * float(signal.atr)
    return stop, tp


def with_direction(signal: Signal, new_direction: str) -> Signal:
    """Flip a signal's direction while keeping its setup geometry.

    Used only by the random-direction benchmark (same signal opportunities,
    same exits/costs, random side).  For S2 the stop becomes the opposite side
    of the range; for S3 the stop uses the opposite excursion extreme.
    """
    new_direction = new_direction.upper()
    if new_direction == signal.direction:
        return signal
    d = direction_sign(new_direction)
    meta: Dict[str, Any] = dict(signal.meta)
    if signal.strategy == config.S2:
        low = meta.get("range_low")
        high = meta.get("range_high")
        if low is None or high is None:
            raise ValueError("S2 signal missing range metadata")
        fixed_stop = low if d > 0 else high
        return replace(signal, direction=new_direction, fixed_stop=fixed_stop,
                       fixed_tp=None, target_rr=signal.target_rr)
    if signal.strategy == config.S3:
        # Mirror the stop/target distances around the signal close so the
        # reversed trade keeps the same geometry and reward:risk.  (Using the
        # opposite excursion extreme would put the fixed middle-band target on
        # the wrong side of the entry for most reversals.)
        if signal.fixed_stop is None or signal.fixed_tp is None:
            raise ValueError("S3 signal missing fixed stop/target for direction flip")
        stop_dist = abs(float(signal.ref_close) - float(signal.fixed_stop))
        tp_dist = abs(float(signal.ref_close) - float(signal.fixed_tp))
        fixed_stop = float(signal.ref_close) + d * stop_dist
        fixed_tp = float(signal.ref_close) - d * tp_dist
        return replace(signal, direction=new_direction, fixed_stop=fixed_stop,
                       fixed_tp=fixed_tp)
    # S1: ATR-based stop/target multipliers apply symmetrically to either side.
    return replace(signal, direction=new_direction)
