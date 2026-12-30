"""Strategy 3 — Quiet-Market Reversal (H1, closed candles only).

Rules (mandate):
- H1 close outside Bollinger(20, 2) starts a setup.
- Entry signal when a subsequent H1 close returns inside the band within 3
  candles (setups expire after 3 candles; a new outside close resets the setup).
- ADX(14) must be < 20 at the signal bar.
- Stop: 0.5 x ATR(14) beyond the most extreme price of the move (lowest low for
  a bullish reversal / highest high for a bearish reversal, from the outside
  close bar through the signal bar inclusive).
- Target: middle Bollinger band at the signal bar (known when the order is
  placed).
- Skip if reward < risk: enforced at the actual fill price by the risk gate
  (min R:R = 1.0 for S3) and recorded as a rejection.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from .. import config
from ..indicators import bollinger, wilder_adx, wilder_atr
from ..models import Bar, Signal


class QuietMarketReversal:
    name = config.S3
    timeframe = "H1"

    def __init__(self, symbol: str,
                 bb_period: int = config.S3_BB_PERIOD,
                 bb_std: float = config.S3_BB_STD,
                 adx_period: int = config.S3_ADX_PERIOD,
                 adx_max: float = config.S3_ADX_MAX,
                 atr_period: int = config.S3_ATR_PERIOD,
                 stop_atr_mult: float = config.S3_STOP_ATR_MULT,
                 max_bars: int = config.S3_MAX_BARS_TO_REENTER):
        self.symbol = symbol
        self.bb_period = bb_period
        self.bb_std = bb_std
        self.adx_period = adx_period
        self.adx_max = adx_max
        self.atr_period = atr_period
        self.stop_atr_mult = stop_atr_mult
        self.max_bars = max_bars
        self._n = -1
        self._signals: Dict[int, Signal] = {}
        # exposed for inspection/tests
        self.middle: List[Optional[float]] = []
        self.upper: List[Optional[float]] = []
        self.lower: List[Optional[float]] = []
        self.adx: List[Optional[float]] = []
        self.atr: List[Optional[float]] = []

    def prepare(self, bars: Sequence[Bar]) -> None:
        n = len(bars)
        highs = [b.high for b in bars]
        lows = [b.low for b in bars]
        closes = [b.close for b in bars]
        self.middle, self.upper, self.lower = bollinger(closes, self.bb_period, self.bb_std)
        self.adx, _, _ = wilder_adx(highs, lows, closes, self.adx_period)
        self.atr = wilder_atr(highs, lows, closes, self.atr_period)
        self._signals = {}
        tf_sec = config.TIMEFRAME_SECONDS[self.timeframe]

        setup: Optional[Dict] = None
        for i in range(n):
            lo = self.lower[i]
            up = self.upper[i]
            mid = self.middle[i]
            if lo is None or up is None or mid is None:
                setup = None
                continue
            c = float(closes[i])
            out_low = c < lo
            out_high = c > up

            if setup is not None and (i - setup["outside_idx"]) > self.max_bars:
                setup = None

            if setup is not None:
                # include this bar in the excursion extreme
                if setup["direction"] == "BUY":
                    setup["extreme_low"] = min(setup["extreme_low"], float(lows[i]))
                else:
                    setup["extreme_high"] = max(setup["extreme_high"], float(highs[i]))

                if out_low or out_high:
                    # a fresh outside close resets the setup window
                    direction = "BUY" if out_low else "SELL"
                    setup = {
                        "direction": direction, "outside_idx": i,
                        "extreme_low": float(lows[i]),
                        "extreme_high": float(highs[i]),
                    }
                    continue

                if lo <= c <= up:
                    adx_i = self.adx[i]
                    atr_i = self.atr[i]
                    if (adx_i is not None and atr_i is not None
                            and adx_i < self.adx_max and atr_i > 0):
                        if setup["direction"] == "BUY":
                            stop = setup["extreme_low"] - self.stop_atr_mult * atr_i
                        else:
                            stop = setup["extreme_high"] + self.stop_atr_mult * atr_i
                        self._signals[i] = Signal(
                            strategy=self.name,
                            symbol=self.symbol,
                            timeframe=self.timeframe,
                            direction=setup["direction"],
                            signal_bar_time=bars[i].time,
                            signal_close_time=bars[i].time + tf_sec,
                            ref_close=c,
                            atr=atr_i,
                            fixed_stop=stop,
                            fixed_tp=mid,
                            meta={
                                "extreme_low": setup["extreme_low"],
                                "extreme_high": setup["extreme_high"],
                                "middle_band": mid,
                                "upper_band": up,
                                "lower_band": lo,
                                "adx": adx_i,
                                "stop_atr_mult": self.stop_atr_mult,
                                "outside_idx": setup["outside_idx"],
                            },
                        )
                    # whether ADX passed or not, this excursion is consumed
                    setup = None
                continue

            if out_low:
                setup = {"direction": "BUY", "outside_idx": i,
                         "extreme_low": float(lows[i]), "extreme_high": float(highs[i])}
            elif out_high:
                setup = {"direction": "SELL", "outside_idx": i,
                         "extreme_low": float(lows[i]), "extreme_high": float(highs[i])}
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
