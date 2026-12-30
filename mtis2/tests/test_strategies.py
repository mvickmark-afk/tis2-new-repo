import datetime as dt
import unittest

from mtis2 import config
from mtis2.indicators import bollinger
from mtis2.models import Bar, resolve_levels
from mtis2.strategies.daily_trend_breakout import DailyTrendBreakout
from mtis2.strategies.london_breakout import LondonBreakout
from mtis2.strategies.quiet_market_reversal import QuietMarketReversal
from mtis2.timeutils import to_london
from mtis2.tests.helpers import ts_utc, ts_london


# ===========================================================================
# Strategy 1 — Daily Trend Breakout
# ===========================================================================
def s1_base_bars(start_ts: int = ts_utc(2025, 1, 1)) -> list:
    """30 flat D1 bars: high 1.10050, low 1.09950, close 1.10000, TR=0.001."""
    bars = []
    for i in range(30):
        t = start_ts + i * 86400
        bars.append(Bar(t, 1.10000, 1.10050, 1.09950, 1.10000, 100.0))
    return bars


class TestDailyTrendBreakout(unittest.TestCase):
    def test_long_and_short_breakout_and_no_signal_inside(self):
        bars = s1_base_bars()
        # bar 30: close above prior 20-bar high (1.10050) -> BUY breakout
        bars.append(Bar(bars[-1].time + 86400, 1.10020, 1.10100, 1.10020, 1.10090, 100.0))
        # bar 31: close below lowest low of previous 20 bars (1.09950) -> SELL
        bars.append(Bar(bars[-1].time + 86400, 1.10090, 1.10100, 1.09900, 1.09920, 100.0))
        # bar 32: close inside the 20-bar range -> no signal
        bars.append(Bar(bars[-1].time + 86400, 1.09920, 1.10020, 1.09900, 1.10000, 100.0))

        strat = DailyTrendBreakout("EURUSD")
        strat.prepare(bars)
        sigs = {s.signal_bar_time: s for s in strat.signals(bars)}
        self.assertIn(bars[30].time, sigs)
        self.assertEqual(sigs[bars[30].time].direction, "BUY")
        self.assertEqual(sigs[bars[30].time].timeframe, "D1")
        self.assertEqual(sigs[bars[30].time].strategy, config.S1)
        self.assertIn(bars[31].time, sigs)
        self.assertEqual(sigs[bars[31].time].direction, "SELL")
        self.assertNotIn(bars[32].time, sigs)
        self.assertEqual(len(sigs), 2)

    def test_signal_only_on_closed_bar_and_atr_levels(self):
        bars = s1_base_bars()
        bars.append(Bar(bars[-1].time + 86400, 1.10020, 1.10100, 1.10020, 1.10090, 100.0))
        strat = DailyTrendBreakout("EURUSD")
        strat.prepare(bars)
        sig = strat.signal_at(bars, 30)
        self.assertIsNotNone(sig)
        self.assertAlmostEqual(sig.atr, 0.00100, places=9)
        self.assertEqual(sig.signal_close_time, bars[30].time + 86400)
        # BUY fill 1.10090 -> SL = fill - 2*ATR, TP = fill + 10*ATR
        sl, tp = resolve_levels(sig, 1.10090)
        self.assertAlmostEqual(sl, 1.10090 - 0.00200, places=9)
        self.assertAlmostEqual(tp, 1.10090 + 0.01000, places=9)
        # signal_at for a bar without breakout is None
        self.assertIsNone(strat.signal_at(bars, 29))

    def test_sell_levels_symmetric(self):
        bars = s1_base_bars()
        bars.append(Bar(bars[-1].time + 86400, 1.10000, 1.10010, 1.09820, 1.09850, 100.0))
        strat = DailyTrendBreakout("EURUSD")
        strat.prepare(bars)
        sig = strat.signal_at(bars, 30)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.direction, "SELL")
        entry = 1.09830
        sl, tp = resolve_levels(sig, entry)
        self.assertAlmostEqual(sl, entry + 2 * sig.atr, places=9)
        self.assertAlmostEqual(tp, entry - 10 * sig.atr, places=9)

    def test_needs_full_lookback_and_atr(self):
        bars = s1_base_bars()[:25]  # < lookback (20) + ATR warm-up window effectively
        # Append a breakout on bar 25 where ATR is defined; should signal
        bars.append(Bar(bars[-1].time + 86400, 1.10020, 1.10100, 1.10020, 1.10090, 100.0))
        strat = DailyTrendBreakout("EURUSD")
        strat.prepare(bars)
        self.assertIsNotNone(strat.signal_at(bars, 25))
        # With only 19 prior bars there is no signal even on a breakout
        short = bars[:20]
        strat2 = DailyTrendBreakout("EURUSD")
        strat2.prepare(short)
        self.assertEqual(strat2.signals(short), [])

    def test_trailing_stop_long_only_in_favour(self):
        bars = [Bar(i, 100, 100 + i, 90 + i, 100, 1.0) for i in range(12)]
        # last 10 bars (idx 2..11) lows: 92..101 -> min 92
        strat = DailyTrendBreakout("EURUSD")
        self.assertEqual(strat.updated_trailing_stop("BUY", 95.0, bars, 11), 95.0)
        self.assertEqual(strat.updated_trailing_stop("BUY", 90.0, bars, 11), 92.0)
        # fewer than 10 bars -> unchanged
        self.assertEqual(strat.updated_trailing_stop("BUY", 90.0, bars, 8), 90.0)

    def test_trailing_stop_short_only_in_favour(self):
        bars = [Bar(i, 100, 110 + i, 100, 100, 1.0) for i in range(12)]
        # last 10 bars (idx 2..11) highs 112..121 -> max 121
        strat = DailyTrendBreakout("EURUSD")
        self.assertEqual(strat.updated_trailing_stop("SELL", 115.0, bars, 11), 115.0)
        self.assertEqual(strat.updated_trailing_stop("SELL", 125.0, bars, 11), 121.0)


# ===========================================================================
# Strategy 2 — London Breakout
# ===========================================================================
LONDON = config.LONDON_TZ_NAME


def _london_ts(day: dt.date, hh: int, mm: int) -> int:
    return ts_london(day.year, day.month, day.day, hh, mm)


def s2_day_bars(day: dt.date, high: float, low: float,
                overrides: dict | None = None) -> list:
    """68 M15 bars 00:00..16:45 London for one day.

    ``overrides`` maps "HH:MM" -> (open, high, low, close).
    Range bars 00:00..06:45 span the full [low, high] while closing at mid.
    """
    mid = (high + low) / 2.0
    overrides = overrides or {}
    bars = []
    t = _london_ts(day, 0, 0)
    for k in range(68):
        hh, mm = divmod(k * 15, 60)
        label = f"{hh:02d}:{mm:02d}"
        ts = t + k * 900
        if label in overrides:
            o, h, l, c = overrides[label]
        elif hh < 7:
            o, h, l, c = mid, high, low, mid
        else:
            o, h, l, c = mid, mid, mid, mid
        bars.append(Bar(ts, float(o), float(h), float(l), float(c), 50.0))
    return bars


def build_s2_history(start: dt.date, n_days: int) -> list:
    bars = []
    for i in range(n_days):
        day = start + dt.timedelta(days=i)
        high = 1.1020 + 0.0001 * i
        low = 1.1000
        bars.extend(s2_day_bars(day, high, low))
    return bars


class TestLondonBreakout(unittest.TestCase):
    START = dt.date(2025, 1, 6)  # GMT: London == UTC

    def _history_and_test_day(self, n_prior: int = 60, test_overrides=None,
                              test_high=1.1015, test_low=1.1005):
        bars = build_s2_history(self.START, n_prior)
        test_day = self.START + dt.timedelta(days=n_prior)
        bars.extend(s2_day_bars(test_day, test_high, test_low, test_overrides))
        return bars, test_day

    def test_breakout_buy_signal_first_close_in_entry_window(self):
        # Prior ranges are ~0.002-0.0079 wide; test day width 0.0010 -> allowed.
        bars, day = self._history_and_test_day(test_overrides={
            # 07:45 closes outside the range but is before the 08:00 entry window
            "07:45": (1.1010, 1.1050, 1.1010, 1.1050),
            "08:00": (1.1010, 1.1012, 1.1008, 1.1010),   # still inside
            "08:15": (1.1010, 1.1025, 1.1010, 1.1020),   # close above 1.1015 -> BUY
            "08:30": (1.1020, 1.1030, 1.1020, 1.1025),   # later breakout ignored
        })
        strat = LondonBreakout("EURUSD")
        strat.prepare(bars)
        sigs = strat.signals(bars)
        self.assertEqual(len(sigs), 1)
        sig = sigs[0]
        self.assertEqual(sig.direction, "BUY")
        self.assertEqual(sig.timeframe, "M15")
        self.assertEqual(sig.signal_bar_time, _london_ts(day, 8, 15))
        self.assertEqual(sig.signal_close_time, _london_ts(day, 8, 30))
        self.assertAlmostEqual(sig.fixed_stop, 1.1005)
        self.assertEqual(sig.target_rr, 1.5)
        self.assertEqual(sig.meta["london_date"], day.isoformat())
        # levels: stop = range low, target = 1.5 x actual risk from fill
        sl, tp = resolve_levels(sig, 1.1016)
        self.assertAlmostEqual(sl, 1.1005)
        self.assertAlmostEqual(tp, 1.1016 + 1.5 * (1.1016 - 1.1005))

    def test_breakout_sell_signal(self):
        bars, day = self._history_and_test_day(test_overrides={
            "08:45": (1.1010, 1.1010, 1.1000, 1.1002),  # close below 1.1005 -> SELL
        })
        strat = LondonBreakout("EURUSD")
        strat.prepare(bars)
        sigs = strat.signals(bars)
        self.assertEqual(len(sigs), 1)
        sig = sigs[0]
        self.assertEqual(sig.direction, "SELL")
        self.assertAlmostEqual(sig.fixed_stop, 1.1015)
        self.assertEqual(sig.signal_bar_time, _london_ts(day, 8, 45))
        sl, tp = resolve_levels(sig, 1.1000)
        self.assertAlmostEqual(sl, 1.1015)
        self.assertAlmostEqual(tp, 1.1000 - 1.5 * (1.1015 - 1.1000))

    def test_one_signal_per_day(self):
        bars, day = self._history_and_test_day(test_overrides={
            "08:15": (1.1010, 1.1025, 1.1010, 1.1020),  # BUY breakout
            "08:30": (1.1010, 1.1012, 1.0990, 1.0995),  # later opposite breakout
        })
        strat = LondonBreakout("EURUSD")
        strat.prepare(bars)
        sigs = strat.signals(bars)
        self.assertEqual(len(sigs), 1)
        self.assertEqual(sigs[0].signal_bar_time, _london_ts(day, 8, 15))

    def test_no_signal_if_close_never_outside(self):
        bars, _ = self._history_and_test_day()
        strat = LondonBreakout("EURUSD")
        strat.prepare(bars)
        self.assertEqual(strat.signals(bars), [])

    def test_skip_when_range_too_wide(self):
        # Test day width = 0.05 (5x wider than every prior day, > p80) -> skip
        bars, _ = self._history_and_test_day(test_high=1.1200, test_low=1.1100,
                                             test_overrides={
                                                 "08:15": (1.1150, 1.1210, 1.1150, 1.1205),
                                             })
        strat = LondonBreakout("EURUSD")
        strat.prepare(bars)
        self.assertEqual(strat.signals(bars), [])
        skipped = strat.skipped_days(bars)
        reasons = list(skipped.values())
        self.assertTrue(any(r.startswith("range_too_wide") for r in reasons))

    def test_skip_when_insufficient_range_history(self):
        bars, _ = self._history_and_test_day(n_prior=30, test_overrides={
            "08:15": (1.1010, 1.1025, 1.1010, 1.1020),
        })
        strat = LondonBreakout("EURUSD")
        strat.prepare(bars)
        self.assertEqual(strat.signals(bars), [])
        self.assertTrue(any(r == "insufficient_range_history"
                            for r in strat.skipped_days(bars).values()))

    def test_skip_when_range_incomplete(self):
        bars, day = self._history_and_test_day(test_overrides={
            "08:15": (1.1010, 1.1025, 1.1010, 1.1020),
        })
        # remove the 00:00 range bar of the test day -> only 27 range bars
        bars = [b for b in bars if b.time != _london_ts(day, 0, 0)]
        strat = LondonBreakout("EURUSD")
        strat.prepare(bars)
        self.assertEqual(strat.signals(bars), [])
        self.assertTrue(any(r == "range_incomplete_or_invalid"
                            for r in strat.skipped_days(bars).values()))

    def test_dst_summer_london_session_in_utc(self):
        # Summer: London = UTC+1. Build history across May-July 2025.
        start = dt.date(2025, 5, 1)
        bars = build_s2_history(start, 60)
        day = start + dt.timedelta(days=60)  # 2025-06-30 (BST)
        bars.extend(s2_day_bars(day, 1.1015, 1.1005, overrides={
            "08:15": (1.1010, 1.1025, 1.1010, 1.1020),
        }))
        strat = LondonBreakout("EURUSD")
        strat.prepare(bars)
        sigs = strat.signals(bars)
        self.assertEqual(len(sigs), 1)
        # 08:15 London (BST) == 07:15 UTC
        self.assertEqual(sigs[0].signal_bar_time, ts_utc(day.year, day.month, day.day, 7, 15))
        self.assertEqual(to_london(sigs[0].signal_bar_time).time(), dt.time(8, 15))

    def test_exit_bar_action(self):
        strat = LondonBreakout("EURUSD")
        day = dt.date(2025, 1, 15)
        entry_ts = _london_ts(day, 8, 30)
        bar_1530 = Bar(_london_ts(day, 15, 30), 1, 1, 1, 1)
        bar_1545 = Bar(_london_ts(day, 15, 45), 1, 1, 1, 1)
        bar_1600 = Bar(_london_ts(day, 16, 0), 1, 1, 1, 1)
        self.assertIsNone(strat.exit_bar_action(bar_1530, entry_ts))
        self.assertEqual(strat.exit_bar_action(bar_1545, entry_ts), "at_close")
        self.assertEqual(strat.exit_bar_action(bar_1600, entry_ts), "at_open")
        next_day = Bar(_london_ts(day + dt.timedelta(days=1), 0, 0), 1, 1, 1, 1)
        self.assertEqual(strat.exit_bar_action(next_day, entry_ts), "at_open")


# ===========================================================================
# Strategy 3 — Quiet-Market Reversal
# ===========================================================================
S3_START = ts_utc(2025, 1, 6)
S3_CYCLE = [100.0, 100.10, 100.0, 99.90]


def _band_at(closes):
    mid, up, lo = bollinger(closes, 20, 2.0)
    return mid[-1], up[-1], lo[-1]


def _s3_quiet_bars(n: int = 45, start: int = S3_START) -> list:
    bars = []
    for i in range(n):
        c = S3_CYCLE[i % 4]
        bars.append(Bar(start + i * 3600, c, c + 0.05, c - 0.05, c, 10.0))
    return bars


def _s3_fixed_point(closes, target_fn, guess: float = 99.85) -> float:
    c = guess
    for _ in range(80):
        c = target_fn(_band_at(closes + [c]))
    return c


def s3_quiet_buy_bars(exc: float = 0.01, delta: float = 0.01) -> list:
    """45 quiet H1 bars (ADX low), bar 45 closes ``exc`` below the lower
    Bollinger band, bar 46 closes ``delta`` back inside the band."""
    bars = _s3_quiet_bars()
    closes = [b.close for b in bars]
    c45 = _s3_fixed_point(closes, lambda band: band[2] - exc)
    bars.append(Bar(S3_START + 45 * 3600, c45 + 0.05, c45 + 0.07, c45 - 0.03, c45, 10.0))
    c46 = _s3_fixed_point(closes + [c45], lambda band: band[2] + delta)
    bars.append(Bar(S3_START + 46 * 3600, c45, max(c45, c46) + 0.02,
                    min(c45, c46) - 0.02, c46, 10.0))
    return bars


def s3_quiet_sell_bars(exc: float = 0.01, delta: float = 0.01) -> list:
    """Mirror image: outside close above upper band, then re-entry below it."""
    bars = _s3_quiet_bars()
    closes = [b.close for b in bars]
    c45 = _s3_fixed_point(closes, lambda band: band[1] + exc, guess=100.15)
    bars.append(Bar(S3_START + 45 * 3600, c45 - 0.05, c45 + 0.03, c45 - 0.07, c45, 10.0))
    c46 = _s3_fixed_point(closes + [c45], lambda band: band[1] - delta, guess=100.15)
    bars.append(Bar(S3_START + 46 * 3600, c45, max(c45, c46) + 0.02,
                    min(c45, c46) - 0.02, c46, 10.0))
    return bars


class TestQuietMarketReversal(unittest.TestCase):
    def test_buy_reversal_signal(self):
        bars = s3_quiet_buy_bars()
        strat = QuietMarketReversal("EURUSD")
        strat.prepare(bars)
        sig = strat.signal_at(bars, 46)
        self.assertIsNotNone(sig, "expected quiet-market BUY reversal at bar 46")
        self.assertEqual(sig.direction, "BUY")
        self.assertEqual(sig.strategy, config.S3)
        self.assertEqual(sig.timeframe, "H1")
        self.assertLess(sig.meta["adx"], 20.0)
        # close at 45 was outside lower band; close at 46 back inside
        self.assertLess(bars[45].close, strat.lower[45])
        self.assertGreaterEqual(bars[46].close, strat.lower[46])
        self.assertLessEqual(bars[46].close, strat.upper[46])
        # stop = most extreme low of move (bars 45..46) - 0.5*ATR(14)
        extreme_low = min(bars[45].low, bars[46].low)
        self.assertAlmostEqual(sig.fixed_stop, extreme_low - 0.5 * strat.atr[46])
        # target = middle band at entry bar
        self.assertAlmostEqual(sig.fixed_tp, strat.middle[46])
        # reward must exceed risk for this test setup
        self.assertGreater(sig.fixed_tp - bars[46].close,
                           bars[46].close - sig.fixed_stop)
        self.assertEqual(sig.meta["outside_idx"], 45)

    def test_sell_reversal_signal(self):
        bars = s3_quiet_sell_bars()
        strat = QuietMarketReversal("EURUSD")
        strat.prepare(bars)
        sig = strat.signal_at(bars, 46)
        self.assertIsNotNone(sig, "expected quiet-market SELL reversal at bar 46")
        self.assertEqual(sig.direction, "SELL")
        self.assertGreater(bars[45].close, strat.upper[45])
        self.assertLessEqual(bars[46].close, strat.upper[46])
        self.assertGreaterEqual(bars[46].close, strat.lower[46])
        extreme_high = max(bars[45].high, bars[46].high)
        self.assertAlmostEqual(sig.fixed_stop, extreme_high + 0.5 * strat.atr[46])
        self.assertAlmostEqual(sig.fixed_tp, strat.middle[46])
        # SELL: reward = close - middle band > risk = stop - close
        self.assertGreater(bars[46].close - sig.fixed_tp,
                           sig.fixed_stop - bars[46].close)

    def test_no_signal_when_close_stays_outside_and_setup_resets(self):
        bars = _s3_quiet_bars()
        closes = [b.close for b in bars]
        c45 = _s3_fixed_point(closes, lambda band: band[2] - 0.01)
        bars.append(Bar(S3_START + 45 * 3600, c45 + 0.05, c45 + 0.07, c45 - 0.03, c45, 10.0))
        # bar 46 remains below the lower band (a new outside close)
        c46 = _s3_fixed_point(closes + [c45], lambda band: band[2] - 0.03)
        bars.append(Bar(S3_START + 46 * 3600, c45, c45 + 0.02, c46 - 0.02, c46, 10.0))
        strat = QuietMarketReversal("EURUSD")
        strat.prepare(bars)
        self.assertIsNone(strat.signal_at(bars, 46))
        # a re-entry at bar 47 now qualifies against the RESET setup (bar 46)
        c47 = _s3_fixed_point(closes + [c45, c46], lambda band: band[2] + 0.01)
        bars.append(Bar(S3_START + 47 * 3600, c46, max(c46, c47) + 0.02,
                        min(c46, c47) - 0.02, c47, 10.0))
        strat.prepare(bars)
        sig = strat.signal_at(bars, 47)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.direction, "BUY")
        self.assertEqual(sig.meta["outside_idx"], 46)
        self.assertAlmostEqual(sig.fixed_stop,
                               min(bars[46].low, bars[47].low) - 0.5 * strat.atr[47])

    def test_adx_above_20_blocks_signal(self):
        # 40 quiet bars then 8 strong up bars -> close outside upper band with
        # ADX > 20; a pullback close back inside the band must NOT signal.
        bars = _s3_quiet_bars(40)
        last = S3_CYCLE[39 % 4]
        for k in range(1, 9):
            c = last + k * 0.4
            prev = last + (k - 1) * 0.4
            bars.append(Bar(S3_START + (39 + k) * 3600, prev, c + 0.05, prev - 0.05, c, 10.0))
        probe = QuietMarketReversal("EURUSD")
        probe.prepare(bars)
        self.assertEqual(len(bars), 48)
        self.assertGreater(bars[47].close, probe.upper[47])
        self.assertGreater(probe.adx[47], 20.0)
        # pullback bar closes inside the band while ADX stays high
        t = bars[-1].time + 3600
        bars.append(Bar(t, bars[-1].close, bars[-1].close + 0.05, 101.8, 102.0, 10.0))
        strat = QuietMarketReversal("EURUSD")
        strat.prepare(bars)
        self.assertGreaterEqual(strat.adx[48], 20.0)
        self.assertLessEqual(bars[48].close, strat.upper[48])
        self.assertGreaterEqual(bars[48].close, strat.lower[48])
        self.assertIsNone(strat.signal_at(bars, 48))
        # with the ADX filter removed the very same bar would signal SELL,
        # proving the block is the ADX rule and not a missing setup
        no_filter = QuietMarketReversal("EURUSD", adx_max=1000.0)
        no_filter.prepare(bars)
        sig = no_filter.signal_at(bars, 48)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.direction, "SELL")
        self.assertGreaterEqual(strat.adx[48], 20.0)

    def test_adx_threshold_strictly_less_than_20(self):
        bars = s3_quiet_buy_bars()
        strat = QuietMarketReversal("EURUSD")
        strat.prepare(bars)
        self.assertLess(strat.adx[46], 20.0)
        # With the threshold lowered just below actual ADX the signal disappears
        strict = QuietMarketReversal("EURUSD", adx_max=strat.adx[46] - 0.01)
        strict.prepare(bars)
        self.assertIsNone(strict.signal_at(bars, 46))


if __name__ == "__main__":
    unittest.main()
