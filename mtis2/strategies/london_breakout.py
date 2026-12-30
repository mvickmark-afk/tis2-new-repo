"""Strategy 2 — London Breakout (M15, session times in Europe/London).

Rules (mandate):
- Range: M15 bars opening 00:00-07:00 Europe/London (28 bars).
- Entry: first M15 close outside the range among bars opening 08:00-11:00
  Europe/London (i.e. closes from 08:15 to 11:00 London); enter at next
  available bid/ask.  (The 07:45 bar closing at 08:00 belongs to the hour before
  the entry window and is not evaluated.)
- Stop: opposite side of the range.  Target: 1.5 x actual risk from fill.
- Skip the day if range width > 80th percentile of the previous 60 valid daily
  ranges (strictly greater; equal is allowed).  Fewer than 60 valid prior
  sessions -> skip.
- One signal/trade per pair per day (the first breakout close of the day is the
  only entry attempt, even if later rejected by risk/news/spread gates).
- Forced exit at 16:00 Europe/London (handled by execution/backtest).
"""
from __future__ import annotations

import datetime as dt
from typing import Dict, List, Optional, Sequence, Tuple

from .. import config
from ..indicators import percentile
from ..models import Bar, Signal
from ..timeutils import to_london


class LondonBreakout:
    name = config.S2
    timeframe = "M15"

    def __init__(self, symbol: str,
                 range_start: dt.time = config.S2_RANGE_START,
                 range_end: dt.time = config.S2_RANGE_END,
                 entry_start: dt.time = config.S2_ENTRY_START,
                 entry_end: dt.time = config.S2_ENTRY_END,
                 exit_time: dt.time = config.S2_EXIT_TIME,
                 lookback_days: int = config.S2_RANGE_LOOKBACK_DAYS,
                 pct: float = config.S2_RANGE_WIDTH_PERCENTILE,
                 target_rr: float = config.S2_TARGET_RR):
        self.symbol = symbol
        self.range_start = range_start
        self.range_end = range_end
        self.entry_start = entry_start
        self.entry_end = entry_end
        self.exit_time = exit_time
        self.lookback_days = lookback_days
        self.pct = pct
        self.target_rr = target_rr
        self._n = -1
        self._signals: Dict[int, Signal] = {}
        self._skipped_days: Dict[dt.date, str] = {}

    # -- preparation -------------------------------------------------------
    def prepare(self, bars: Sequence[Bar]) -> None:
        self._signals = {}
        self._skipped_days = {}
        n = len(bars)
        self._n = n

        # Group M15 bars by London date and classify their open time.
        range_bars: Dict[dt.date, List[int]] = {}
        entry_bars: Dict[dt.date, List[int]] = {}
        for i, b in enumerate(bars):
            lt = to_london(b.time)
            t = lt.time()
            if self.range_start <= t < self.range_end:
                range_bars.setdefault(lt.date(), []).append(i)
            elif self.entry_start <= t < self.entry_end:
                entry_bars.setdefault(lt.date(), []).append(i)

        # Daily ranges (only complete 28-bar sessions are valid).
        daily: Dict[dt.date, Tuple[float, float, float]] = {}
        for d, idxs in range_bars.items():
            if len(idxs) != config.S2_RANGE_BARS_REQUIRED:
                continue
            high = max(bars[j].high for j in idxs)
            low = min(bars[j].low for j in idxs)
            width = high - low
            if width <= 0:
                continue
            daily[d] = (high, low, width)

        all_dates = sorted(set(range_bars) | set(entry_bars))
        valid_dates = sorted(daily)
        tf_sec = config.TIMEFRAME_SECONDS[self.timeframe]

        for d in all_dates:
            entry_idxs = entry_bars.get(d, [])
            if not entry_idxs:
                continue
            if d not in daily:
                self._skipped_days[d] = "range_incomplete_or_invalid"
                continue
            prior_dates = [pd for pd in valid_dates if pd < d]
            if len(prior_dates) < self.lookback_days:
                self._skipped_days[d] = "insufficient_range_history"
                continue
            prior_widths = [daily[pd][2] for pd in prior_dates[-self.lookback_days:]]
            p80 = percentile(prior_widths, self.pct)
            high, low, width = daily[d]
            if p80 is not None and width > p80:
                self._skipped_days[d] = f"range_too_wide({width:.6g}>{p80:.6g})"
                continue
            # First close in the entry window outside the range.
            for i in entry_idxs:
                close = bars[i].close
                direction = None
                if close > high:
                    direction = "BUY"
                elif close < low:
                    direction = "SELL"
                if direction is None:
                    continue
                fixed_stop = low if direction == "BUY" else high
                self._signals[i] = Signal(
                    strategy=self.name,
                    symbol=self.symbol,
                    timeframe=self.timeframe,
                    direction=direction,
                    signal_bar_time=bars[i].time,
                    signal_close_time=bars[i].time + tf_sec,
                    ref_close=close,
                    fixed_stop=fixed_stop,
                    target_rr=self.target_rr,
                    meta={
                        "range_high": high, "range_low": low,
                        "range_width": width, "p80": p80,
                        "london_date": d.isoformat(),
                    },
                )
                break  # one signal per day
        # Days where no close broke out simply have no signal.

    def _ensure(self, bars: Sequence[Bar]) -> None:
        if self._n != len(bars):
            self.prepare(bars)

    def signal_at(self, bars: Sequence[Bar], i: int) -> Optional[Signal]:
        self._ensure(bars)
        return self._signals.get(i)

    def signals(self, bars: Sequence[Bar]) -> List[Signal]:
        self._ensure(bars)
        return [self._signals[i] for i in sorted(self._signals)]

    def skipped_days(self, bars: Sequence[Bar]) -> Dict[dt.date, str]:
        self._ensure(bars)
        return dict(self._skipped_days)

    # -- session exit ------------------------------------------------------
    def exit_bar_action(self, bar: Bar, entry_ts: int) -> Optional[str]:
        """Return 'at_open' / 'at_close' when this bar forces a 16:00 exit.

        * 'at_open': the bar opens at/after 16:00 London on the entry day (or on
          a later day, e.g. missing bars) -> exit at the bar open.
        * 'at_close': the bar closes at/after 16:00 London on the entry day
          (the 15:45-16:00 bar) -> exit at the bar close if still open after
          intrabar SL/TP checks.
        """
        entry_lt = to_london(entry_ts)
        bar_lt = to_london(bar.time)
        bar_close_lt = to_london(bar.time + config.TIMEFRAME_SECONDS["M15"])
        if bar_lt.date() > entry_lt.date():
            return "at_open"
        if bar_lt.date() == entry_lt.date():
            if bar_lt.time() >= self.exit_time:
                return "at_open"
            if bar_close_lt.time() >= self.exit_time or bar_close_lt.date() > bar_lt.date():
                return "at_close"
        return None
