import datetime as dt
import unittest

from mtis2 import config
from mtis2.backtest import (BacktestEngine, BacktestTrade, compute_metrics,
                            concentration_checks, evaluate_pass_criteria,
                            run_backtest, run_random_benchmark)
from mtis2.calendar import EconomicCalendar
from mtis2.models import Bar
from mtis2.risk import SymbolSpec
from mtis2.tests.helpers import eurusd_spec, ts_utc


def flat_d1_series(symbol, n=400, start=ts_utc(2014, 3, 2), base=1.10000,
                   half=0.0010):
    """Flat D1 series; no breakout (close == mid of range) -> no signals."""
    return [Bar(start + i * 86400, base, base + half, base - half, base, 100.0)
            for i in range(n)]


def breakout_d1_series(symbol, n=400, start=ts_utc(2014, 3, 2)):
    """D1 series where bar n-2 breaks out above prior-20 high -> entry on bar n-1."""
    bars = []
    for i in range(n - 2):
        t = start + i * 86400
        bars.append(Bar(t, 1.10000, 1.10050, 1.09950, 1.10000, 100.0))
    t = start + (n - 2) * 86400
    bars.append(Bar(t, 1.10020, 1.10100, 1.10020, 1.10090, 100.0))  # breakout close
    t = start + (n - 1) * 86400
    bars.append(Bar(t, 1.10090, 1.11200, 1.10090, 1.10150, 100.0))  # entry bar -> TP hit
    return bars


class TestBacktestBasics(unittest.TestCase):
    def setUp(self):
        self.specs = {"EURUSD": eurusd_spec()}
        self.cal = EconomicCalendar(events=[], coverage=None)

    def test_flat_series_no_signals_no_trades(self):
        bars = flat_d1_series("EURUSD")
        res = run_backtest({("EURUSD", "D1"): bars}, self.specs,
                           calendar=self.cal, strategies=[config.S1],
                           start_ts=ts_utc(2014, 3, 2),
                           end_ts=ts_utc(2014, 3, 2) + 400 * 86400)
        self.assertEqual(res["metrics"]["trades"], 0)
        self.assertEqual(res["signals_emitted"], 0)
        self.assertEqual(res["ending_balance"], res["starting_balance"])

    def test_one_breakout_trade_wins(self):
        bars = breakout_d1_series("EURUSD")
        res = run_backtest({("EURUSD", "D1"): bars}, self.specs,
                           calendar=self.cal, strategies=[config.S1],
                           start_ts=ts_utc(2014, 3, 2),
                           end_ts=ts_utc(2014, 3, 2) + 400 * 86400)
        self.assertEqual(res["metrics"]["trades"], 1,
                         f"expected 1 trade (skips={res['skipped']})")
        t = res["trades"][0]
        self.assertEqual(t.direction, "BUY")
        self.assertEqual(t.exit_reason, "TP")
        self.assertGreater(t.net_pnl, 0)
        self.assertEqual(res["metrics"]["profit_factor"], float("inf"))

    def test_end_ts_excludes_trades_outside_window(self):
        bars = breakout_d1_series("EURUSD", n=400, start=ts_utc(2014, 3, 2))
        # end window before the breakout bar closes -> no trade
        end = ts_utc(2014, 3, 2) + 398 * 86400  # before last bar close
        res = run_backtest({("EURUSD", "D1"): bars}, self.specs,
                           calendar=self.cal, strategies=[config.S1],
                           start_ts=ts_utc(2014, 3, 2), end_ts=end)
        self.assertEqual(res["metrics"]["trades"], 0)

    def test_spread_stress_reduces_profit(self):
        bars = breakout_d1_series("EURUSD")
        normal = run_backtest({("EURUSD", "D1"): bars}, self.specs,
                              calendar=self.cal, strategies=[config.S1],
                              start_ts=ts_utc(2014, 3, 2),
                              end_ts=ts_utc(2014, 3, 2) + 400 * 86400)
        stressed = run_backtest({("EURUSD", "D1"): bars}, self.specs,
                                calendar=self.cal, strategies=[config.S1],
                                start_ts=ts_utc(2014, 3, 2),
                                end_ts=ts_utc(2014, 3, 2) + 400 * 86400,
                                spread_stress=True)
        # A TP-relative trade scales entry and target together, so spread stress
        # may not change a single win; the key property is it never improves it.
        self.assertLessEqual(stressed["metrics"]["net_profit"],
                             normal["metrics"]["net_profit"])


class TestSLPriority(unittest.TestCase):
    def setUp(self):
        self.specs = {"EURUSD": eurusd_spec()}
        self.cal = EconomicCalendar(events=[], coverage=None)

    def test_both_sl_and_tp_touched_counts_as_loss(self):
        # 24 flat D1 bars, bar 24 breaks out above prior-20 high, bar 25 (entry
        # bar) has a wide range that touches both SL and TP -> SL priority = loss.
        start = ts_utc(2025, 1, 6)
        bars = [Bar(start + i * 86400, 1.10000, 1.10050, 1.09950, 1.10000, 100.0)
                for i in range(24)]
        bars.append(Bar(start + 24 * 86400, 1.10020, 1.10100, 1.10020, 1.10090,
                        100.0))  # breakout close above prior-20 high (1.10050)
        # entry bar: open 1.10090, low below SL, high above TP -> both hit
        bars.append(Bar(start + 25 * 86400, 1.10090, 1.11200, 1.09700, 1.10000,
                        100.0))
        res = run_backtest({("EURUSD", "D1"): bars}, self.specs,
                           calendar=self.cal, strategies=[config.S1],
                           start_ts=start, end_ts=start + 26 * 86400)
        self.assertEqual(res["metrics"]["trades"], 1,
                         f"expected 1 trade, got {res['metrics']['trades']} "
                         f"(skips={res['skipped']})")
        t = res["trades"][0]
        self.assertEqual(t.exit_reason, "SL")
        self.assertLess(t.net_pnl, 0)


class TestMetricsAndCriteria(unittest.TestCase):
    def test_compute_metrics_shape(self):
        trades = [
            BacktestTrade(strategy=config.S1, symbol="EURUSD", direction="BUY",
                          signal_bar_time=1, signal_close_time=2, entry_time=3,
                          exit_time=4, entry_price=1.1, exit_price=1.11, lot=0.1,
                          risk_amount=10.0, spread=0.0001, slippage=0.00001,
                          commission=0.0, swap=0.0, gross_pnl=10.0, net_pnl=10.0,
                          r_multiple=1.0, exit_reason="TP"),
            BacktestTrade(strategy=config.S1, symbol="EURUSD", direction="BUY",
                          signal_bar_time=5, signal_close_time=6, entry_time=7,
                          exit_time=8, entry_price=1.1, exit_price=1.09, lot=0.1,
                          risk_amount=10.0, spread=0.0001, slippage=0.00001,
                          commission=0.0, swap=0.0, gross_pnl=-10.0, net_pnl=-10.0,
                          r_multiple=-1.0, exit_reason="SL"),
        ]
        m = compute_metrics(trades, 10000.0)
        self.assertEqual(m["trades"], 2)
        self.assertEqual(m["wins"], 1)
        self.assertEqual(m["losses"], 1)
        self.assertAlmostEqual(m["win_rate"], 0.5)
        self.assertAlmostEqual(m["profit_factor"], 1.0)
        # peak 10010, trough 10000 -> dd 10 / 10010 = 0.0999%
        self.assertAlmostEqual(m["max_drawdown_pct"], 0.0999, places=4)
        self.assertEqual(m["net_profit"], 0.0)

    def test_concentration_checks(self):
        # best symbol EURUSD 90/100 = 90% > 50% -> fail
        m = {"net_profit": 100.0,
             "by_symbol": {"EURUSD": {"net": 90.0}, "GBPUSD": {"net": 10.0}},
             "by_year": {"2024": {"net": 60.0}, "2025": {"net": 40.0}}}
        c = concentration_checks(m)
        self.assertFalse(c["passed"])
        self.assertEqual(c["best_symbol"], "EURUSD")
        self.assertAlmostEqual(c["best_symbol_share"], 0.9)
        self.assertEqual(c["net_ex_best_symbol"], 10.0)

        # balanced across 3 symbols and 2 years, no single source > 50% -> pass
        m2 = {"net_profit": 100.0,
              "by_symbol": {"EURUSD": {"net": 40.0}, "GBPUSD": {"net": 35.0},
                            "USDJPY": {"net": 25.0}},
              "by_year": {"2024": {"net": 40.0}, "2025": {"net": 35.0},
                          "2026": {"net": 25.0}}}
        c2 = concentration_checks(m2)
        self.assertTrue(c2["passed"])
        self.assertLess(c2["best_symbol_share"], 0.5)
        self.assertLess(c2["best_year_share"], 0.5)

    def test_pass_criteria(self):
        m = {"trades": 250, "net_profit": 500.0, "profit_factor": 1.5,
             "max_drawdown_pct": 5.0,
             "by_symbol": {"EURUSD": {"net": 200.0}, "GBPUSD": {"net": 200.0},
                           "USDJPY": {"net": 100.0}},
             "by_year": {"2024": {"net": 200.0}, "2025": {"net": 200.0},
                         "2026": {"net": 100.0}}}
        result = {"metrics": m}
        # no random/stress -> those checks False -> not passed
        r = evaluate_pass_criteria(result)
        self.assertTrue(r["checks"]["sufficient_trades"])
        self.assertTrue(r["checks"]["profitable_after_costs"])
        self.assertTrue(r["concentration"]["passed"])
        self.assertFalse(r["passed"])  # random & stress checks missing

    def test_pass_criteria_all_pass(self):
        m = {"trades": 250, "net_profit": 500.0, "profit_factor": 1.5,
             "max_drawdown_pct": 5.0,
             "by_symbol": {"EURUSD": {"net": 200.0}, "GBPUSD": {"net": 200.0},
                           "USDJPY": {"net": 100.0}},
             "by_year": {"2024": {"net": 200.0}, "2025": {"net": 200.0},
                         "2026": {"net": 100.0}}}
        result = {"metrics": m}
        stress = {"metrics": {"net_profit": 400.0, "profit_factor": 1.3}}
        random_res = {"net_p95": 100.0, "pf_median": 0.9}
        r = evaluate_pass_criteria(result, stress_result=stress,
                                   random_result=random_res)
        self.assertTrue(r["passed"])
        self.assertTrue(r["checks"]["better_than_random"])
        self.assertTrue(r["checks"]["profitable_spread_plus_50"])

    def test_insufficient_trades(self):
        m = {"trades": 50, "net_profit": 500.0, "profit_factor": 2.0,
             "max_drawdown_pct": 5.0,
             "by_symbol": {"EURUSD": {"net": 500.0}},
             "by_year": {"2024": {"net": 500.0}}}
        r = evaluate_pass_criteria({"metrics": m})
        self.assertTrue(r["insufficient_evidence"])
        self.assertFalse(r["passed"])


class TestRandomBenchmark(unittest.TestCase):
    def setUp(self):
        self.specs = {"EURUSD": eurusd_spec()}
        self.cal = EconomicCalendar(events=[], coverage=None)

    def test_random_runs_without_crash(self):
        bars = flat_d1_series("EURUSD", n=300)
        res = run_random_benchmark({("EURUSD", "D1"): bars}, self.specs,
                                   calendar=self.cal, strategies=[config.S1],
                                   start_ts=ts_utc(2014, 3, 2),
                                   end_ts=ts_utc(2014, 3, 2) + 299 * 86400,
                                   seeds=range(5))
        self.assertEqual(res["runs"], 5)
        self.assertIsInstance(res["net_mean"], float)
        # flat series -> no signals -> net 0
        self.assertEqual(res["net_mean"], 0.0)


if __name__ == "__main__":
    unittest.main()
