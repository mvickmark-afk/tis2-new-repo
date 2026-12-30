"""Strategy 1 — Daily Trend Breakout (D1, closed candles only).

Rules (mandate):
- Long when the D1 close is above the highest high of the previous 20 D1 candles.
- Short when the D1 close is below the lowest low of the previous 20 D1 candles.
- Initial stop 2 x ATR(20) from fill; safety TP 10 x ATR(20) from fill.
- Trailing stop: long = lowest low of the last 10 completed D1 candles, short =
  highest high of the last 10 completed D1 candles, updated on completed bars and
  only ever moved in the trade's favour.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from .. import config
from ..indicators import wilder_atr
from ..models import Bar, Signal


class DailyTrendBreakout:
    name = config.S1
    timeframe = "D1"

    def __init__(self, symbol: str,
                 lookback: int = config.S1_LOOKBACK,
                 atr_period: int = config.S1_ATR_PERIOD,
                 stop_atr_mult: float = config.S1_STOP_ATR_MULT,
                 tp_atr_mult: float = config.S1_TP_ATR_MULT,
                 trail_lookback: int = config.S1_TRAIL_LOOKBACK):
        self.symbol = symbol
        self.lookback = lookback
        self.atr_period = atr_period
        self.stop_atr_mult = stop_atr_mult
        self.tp_atr_mult = tp_atr_mult
        self.trail_lookback = trail_lookback
        self._n = -1
        self._atr: List[Optional[float]] = []
        self._signals: Dict[int, Signal] = {}

    def prepare(self, bars: Sequence[Bar]) -> None:
        highs = [b.high for b in bars]
        lows = [b.low for b in bars]
        closes = [b.close for b in bars]
        self._atr = wilder_atr(highs, lows, closes, self.atr_period)
        self._signals = {}
        n = len(bars)
        tf_sec = config.TIMEFRAME_SECONDS[self.timeframe]
        for i in range(self.lookback, n):
            atr_i = self._atr[i]
            if atr_i is None or atr_i <= 0:
                continue
            prior_high = max(highs[i - self.lookback:i])
            prior_low = min(lows[i - self.lookback:i])
            close = closes[i]
            direction = None
            if close > prior_high:
                direction = "BUY"
            elif close < prior_low:
                direction = "SELL"
            if direction is None:
                continue
            self._signals[i] = Signal(
                strategy=self.name,
                symbol=self.symbol,
                timeframe=self.timeframe,
                direction=direction,
                signal_bar_time=bars[i].time,
                signal_close_time=bars[i].time + tf_sec,
                ref_close=close,
                atr=atr_i,
                stop_atr_mult=self.stop_atr_mult,
                tp_atr_mult=self.tp_atr_mult,
                meta={"lookback": self.lookback, "prior_high": prior_high,
                      "prior_low": prior_low, "atr": atr_i},
            )
        self._n = n

    def _ensure(self, bars: Sequence[Bar]) -> None:
        if self._n != len(bars):
            self.prepare(bars)

    def signal_at(self, bars: Sequence[Bar], i: int) -> Optional[Signal]:
        self._ensure(bars)
        return self._signals.get(i)

    def signals(self, bars: Sequence[Bar]) -> List[Signal]:
        self._ensure(bars)
        return [self._signals[i] for i in sorted(self._signals)]

    # -- trailing stop -----------------------------------------------------
    def updated_trailing_stop(self, direction: str, current_stop: float,
                              bars: Sequence[Bar], closed_index: int) -> float:
        """Trailing stop after ``bars[closed_index]`` has completed.

        Long: lowest low of the last 10 completed D1 candles, only if it is
        higher than the current stop.  Short: highest high of the last 10
        completed D1 candles, only if it is lower than the current stop.
        """
        lb = self.trail_lookback
        if closed_index + 1 < lb:
            return current_stop
        window = bars[closed_index - lb + 1:closed_index + 1]
        if direction == "BUY":
            candidate = min(b.low for b in window)
            return max(current_stop, candidate)
        candidate = max(b.high for b in window)
        return min(current_stop, candidate)
