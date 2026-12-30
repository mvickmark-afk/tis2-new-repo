import datetime as dt
import unittest

from mtis2 import config
from mtis2.calendar import CalendarEvent, EconomicCalendar
from mtis2.execution import (PaperExecutionEngine, DemoOrderExecutor,
                             demo_orders_approved)
from mtis2.journal_store import MTIS2Journal
from mtis2.models import Bar, Signal
from mtis2.risk import AccountState, RiskDecision, RiskGate, SymbolSpec
from mtis2.tests.helpers import copy_live_journal, eurusd_spec, make_tmpdir, ts_utc


def s1_signal(symbol="EURUSD", direction="BUY", atr=0.0010) -> Signal:
    return Signal(
        strategy=config.S1, symbol=symbol, timeframe="D1", direction=direction,
        signal_bar_time=ts_utc(2025, 1, 6), signal_close_time=ts_utc(2025, 1, 7),
        ref_close=1.10000, atr=atr, stop_atr_mult=2.0, tp_atr_mult=10.0,
    )


def s2_signal(symbol="EURUSD", direction="BUY", stop=1.09800, rr=1.5) -> Signal:
    return Signal(
        strategy=config.S2, symbol=symbol, timeframe="M15", direction=direction,
        signal_bar_time=ts_utc(2025, 1, 6, 8, 15), signal_close_time=ts_utc(2025, 1, 6, 8, 30),
        ref_close=1.10000, fixed_stop=stop, target_rr=rr,
        meta={"range_high": 1.10050, "range_low": stop},
    )


def make_engine(journal, specs, status_map, initial_balance=10000.0, cal=None):
    return PaperExecutionEngine(
        journal, specs, calendar=cal or EconomicCalendar(events=[], coverage=None),
        strategy_status=status_map, initial_balance=initial_balance,
    )


class TestExecutionDefaults(unittest.TestCase):
    def test_demo_orders_not_approved_by_default(self):
        self.assertFalse(demo_orders_approved())

    def test_demo_executor_blocked_without_flag(self):
        with self.assertRaises(PermissionError):
            DemoOrderExecutor(mt5_conn=object(), journal=None, specs={},
                              allow_demo_orders=False)
        with self.assertRaises(PermissionError):
            DemoOrderExecutor(mt5_conn=object(), journal=None, specs={},
                              allow_demo_orders=True)


class TestPaperEngineBenchAndSignal(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmpdir()
        self.db = copy_live_journal(self.tmp)
        self.journal = MTIS2Journal(self.db)
        self.specs = {"EURUSD": eurusd_spec(), "GBPUSD": eurusd_spec(symbol="GBPUSD")}
        self.engine = make_engine(self.journal, self.specs,
                                  {config.S1: "benched", config.S2: "benched",
                                   config.S3: "benched"})

    def test_benched_strategy_records_paper_signal_and_no_trade(self):
        sig = s1_signal("EURUSD", "BUY")
        now_ts = ts_utc(2025, 1, 7)
        res = self.engine.handle_signal(sig, now_ts, 1.09990, 1.10000,
                                        spec=self.specs["EURUSD"])
        self.assertEqual(res["action"], "bench_recorded")
        self.assertIsNone(res["trade_id"])
        rows = self.journal.get_paper_signals(config.S1, "EURUSD")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "bench_recorded")
        self.assertEqual(self.engine.positions, {})

    def test_duplicate_signal_not_reopened(self):
        sig = s1_signal("EURUSD", "BUY")
        now_ts = ts_utc(2025, 1, 7)
        r1 = self.engine.handle_signal(sig, now_ts, 1.09990, 1.10000,
                                       spec=self.specs["EURUSD"])
        self.assertEqual(r1["action"], "bench_recorded")
        r2 = self.engine.handle_signal(sig, now_ts, 1.09990, 1.10000,
                                       spec=self.specs["EURUSD"])
        self.assertEqual(r2["action"], "duplicate")


class TestActiveSignalFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmpdir()
        self.db = copy_live_journal(self.tmp)
        self.journal = MTIS2Journal(self.db)
        self.specs = {"EURUSD": eurusd_spec()}
        self.engine = make_engine(self.journal, self.specs,
                                  {config.S1: "active"})

    def test_active_signal_opens_paper_trade(self):
        sig = s1_signal("EURUSD", "BUY")
        now_ts = ts_utc(2025, 1, 7)
        res = self.engine.handle_signal(sig, now_ts, 1.09990, 1.10000,
                                        spec=self.specs["EURUSD"])
        self.assertEqual(res["action"], "paper_opened", res)
        trade_id = res["trade_id"]
        self.assertIsInstance(trade_id, int)
        self.assertIn(trade_id, self.engine.positions)
        pos = self.engine.positions[trade_id]
        self.assertEqual(pos.strategy, config.S1)
        self.assertEqual(pos.symbol, "EURUSD")
        self.assertEqual(pos.direction, "BUY")
        # balance 10000 -> budget $25; stop dist 0.0020 -> $200/lot -> lot 0.12,
        # risk $24. entry = ask + 1pt slippage = 1.10001
        self.assertAlmostEqual(pos.entry_price, 1.10001)
        self.assertAlmostEqual(pos.stop_loss, 1.10001 - 0.0020, places=5)
        self.assertAlmostEqual(pos.take_profit, 1.10001 + 0.0100, places=5)
        self.assertAlmostEqual(pos.lot, 0.12)
        self.assertAlmostEqual(pos.risk_amount, 24.0)
        self.assertEqual(len(self.engine.positions), 1)

    def test_spread_too_wide_skips_signal(self):
        sig = s1_signal("EURUSD", "BUY")  # stop dist 0.0020
        now_ts = ts_utc(2025, 1, 7)
        res = self.engine.handle_signal(sig, now_ts, bid=1.09500, ask=1.10000,
                                        spec=self.specs["EURUSD"])
        self.assertEqual(res["action"], "skipped_risk")
        self.assertEqual(self.engine.positions, {})

    def test_signal_bar_time_recorded(self):
        sig = s1_signal("EURUSD", "BUY")
        now_ts = ts_utc(2025, 1, 7)
        res = self.engine.handle_signal(sig, now_ts, 1.09990, 1.10000,
                                        spec=self.specs["EURUSD"])
        self.assertEqual(res["action"], "paper_opened")
        row = self.journal.get_paper_signals(config.S1, "EURUSD")[0]
        self.assertEqual(row["signal_bar_time"],
                         dt.datetime.fromtimestamp(sig.signal_bar_time,
                                                   dt.timezone.utc).isoformat())


class TestNewsFilterIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmpdir()
        self.db = copy_live_journal(self.tmp)
        self.journal = MTIS2Journal(self.db)
        self.specs = {"EURUSD": eurusd_spec()}
        self.now_ts = ts_utc(2025, 1, 7)

    def _engine(self, events, strategy=config.S2):
        cal = EconomicCalendar(events=[CalendarEvent(ts=t, currency=c, name=n)
                                       for t, c, n in events],
                               coverage=(ts_utc(2025, 1, 1), ts_utc(2025, 2, 1)))
        return make_engine(self.journal, self.specs, {strategy: "active"}, cal=cal)

    def test_signal_inside_news_window_blocked(self):
        # S2 signal close at 8:30 with a EUR high-impact event at 8:30 -> blocked
        event_ts = ts_utc(2025, 1, 6, 8, 30)
        engine = self._engine([(event_ts, "EUR", "ECB Rate Decision")])
        sig = s2_signal("EURUSD", "BUY")
        res = engine.handle_signal(sig, event_ts, 1.09990, 1.10000,
                                   spec=self.specs["EURUSD"])
        self.assertEqual(res["action"], "skipped_news", res)
        self.assertIn("news_block", res.get("news_status", ""))
        self.assertEqual(engine.positions, {})

    def test_signal_outside_news_window_allowed(self):
        # event 40 min after signal close -> outside +/-30 min -> allowed
        event_ts = ts_utc(2025, 1, 6, 9, 10)
        engine = self._engine([(event_ts, "EUR", "ECB Rate Decision")])
        sig = s2_signal("EURUSD", "BUY")
        res = engine.handle_signal(sig, ts_utc(2025, 1, 6, 8, 30), 1.09990,
                                   1.10000, spec=self.specs["EURUSD"])
        self.assertEqual(res["action"], "paper_opened", res)


class TestOnTick(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmpdir()
        self.db = copy_live_journal(self.tmp)
        self.journal = MTIS2Journal(self.db)
        self.specs = {"EURUSD": eurusd_spec()}
        self.engine = make_engine(self.journal, self.specs,
                                  {config.S1: "active", config.S2: "active"})
        self.now_ts = ts_utc(2025, 1, 7)

    def test_tick_hits_sl_closes_paper_position(self):
        sig = s1_signal("EURUSD", "BUY", atr=0.0010)
        res = self.engine.handle_signal(sig, self.now_ts, 1.09990, 1.10000,
                                        spec=self.specs["EURUSD"])
        trade_id = res["trade_id"]
        pos = self.engine.positions[trade_id]
        sl = pos.stop_loss
        closed = self.engine.on_tick("EURUSD", bid=sl - 0.00005, ask=sl + 0.00001,
                                     now_ts=self.now_ts + 60)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["reason"], "SL")
        self.assertNotIn(trade_id, self.engine.positions)
        # risk_amount is $24; slippage adds a small extra cost -> slightly more than -24
        self.assertLess(closed[0]["pnl"], -23.0)

    def test_tick_hits_tp_closes_paper_position(self):
        sig = s1_signal("EURUSD", "BUY", atr=0.0010)
        res = self.engine.handle_signal(sig, self.now_ts, 1.09990, 1.10000,
                                        spec=self.specs["EURUSD"])
        trade_id = res["trade_id"]
        tp = self.engine.positions[trade_id].take_profit
        closed = self.engine.on_tick("EURUSD", bid=tp + 0.0001, ask=tp + 0.00011,
                                     now_ts=self.now_ts + 60)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["reason"], "TP")

    def test_update_s1_trailing_no_position_no_crash(self):
        bars = [Bar(i, 100.0 + i * 0.1, 101.0 + i * 0.1, 99.0 + i * 0.1,
                    100.0 + i * 0.1) for i in range(12)]
        self.engine.update_s1_trailing("EURUSD", bars, 11)
        self.assertEqual(len(self.engine.positions), 0)


if __name__ == "__main__":
    unittest.main()
