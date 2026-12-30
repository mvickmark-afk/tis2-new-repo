import datetime as dt
import threading
import unittest
from unittest import mock

from mtis2 import config
from mtis2.execution import PaperExecutionEngine
from mtis2.journal_store import MTIS2Journal
from mtis2.models import Bar, Signal
from mtis2.risk import RiskGate, SymbolSpec
from mtis2.scheduler import PaperScheduler, SchedulerState, SingleInstanceLock
from mtis2.tests.helpers import copy_live_journal, eurusd_spec, make_tmpdir


def s1_signal(symbol="EURUSD", bar_time=1736121600, direction="BUY") -> Signal:
    return Signal(
        strategy=config.S1, symbol=symbol, timeframe="D1", direction=direction,
        signal_bar_time=bar_time, signal_close_time=bar_time + 86400,
        ref_close=1.10000, atr=0.0010, stop_atr_mult=2.0, tp_atr_mult=10.0,
    )


class TestSingleInstanceLock(unittest.TestCase):
    def test_acquire_and_release(self):
        lock = SingleInstanceLock(name="Local\\MTIS2_TestLock_" + str(dt.datetime.now().timestamp()),
                                  lock_file=None if False else make_tmpdir() / "lock.test")
        self.assertTrue(lock.acquire())
        self.assertTrue(lock.acquired)
        lock2 = SingleInstanceLock(name=lock.name, lock_file=lock.lock_file)
        self.assertFalse(lock2.acquire())
        lock.release()
        lock3 = SingleInstanceLock(name=lock.name, lock_file=lock.lock_file)
        self.assertTrue(lock3.acquire())
        lock3.release()

    def test_release_idempotent(self):
        lock = SingleInstanceLock(name="Local\\MTIS2_TestLock2", lock_file=make_tmpdir() / "lock2.test")
        lock.release()  # not acquired -> no error


class TestSchedulerState(unittest.TestCase):
    def test_get_set(self):
        tmp = make_tmpdir()
        state = SchedulerState(tmp / "state.db")
        self.assertIsNone(state.get("missing"))
        state.set("last_bar|S1|EURUSD", "1736121600")
        self.assertEqual(state.get("last_bar|S1|EURUSD"), "1736121600")
        state.set("last_bar|S1|EURUSD", "1736208000")
        self.assertEqual(state.get("last_bar|S1|EURUSD"), "1736208000")


class FakeDataSource:
    def __init__(self, bars_by_key):
        self.bars_by_key = {k: list(v) for k, v in bars_by_key.items()}
        self.quotes = {"EURUSD": (1.09990, 1.10000)}
        self.calls = []

    def get_closed_bars(self, symbol, timeframe, max_bars=None):
        return self.bars_by_key.get((symbol, timeframe), [])

    def get_tick(self, symbol):
        if symbol not in self.quotes:
            return None
        b, a = self.quotes[symbol]
        return {"time": dt.datetime.now(dt.timezone.utc).timestamp(), "bid": b, "ask": a}


def s1_bars(n=40, start=1736121600):
    # bars 0..n-1 flat; last bar (index n-1) closes above prior 20 high -> BUY
    bars = []
    for i in range(n):
        t = start + i * 86400
        bars.append(Bar(t, 1.10000, 1.10050, 1.09950, 1.10000, 100.0))
    bars.append(Bar(start + n * 86400, 1.10020, 1.10100, 1.10020, 1.10090, 100.0))
    return bars


class TestPaperScheduler(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmpdir()
        self.db = copy_live_journal(self.tmp)
        self.journal = MTIS2Journal(self.db)
        specs = {"EURUSD": eurusd_spec()}
        self.engine = PaperExecutionEngine(
            self.journal, specs,
            strategy_status={config.S1: "active"},
        )
        bars = s1_bars()
        self.ds = FakeDataSource({("EURUSD", "D1"): bars})
        self.state = SchedulerState(self.tmp / "state.db")
        self.sched = PaperScheduler(self.ds, self.engine, state=self.state,
                                    strategies=[config.S1],
                                    symbols_by_strategy={config.S1: ["EURUSD"]},
                                    fetch_bars={"D1": 200},
                                    now_fn=lambda: 1736121600.0)

    def test_poll_emits_signal_and_opens_paper_trade(self):
        # first poll: state empty -> evaluate latest closed bar only
        summary = self.sched.poll_once()
        sigs = [s for s in summary["signals"] if s["symbol"] == "EURUSD"]
        self.assertTrue(any(s["action"] == "paper_opened" for s in sigs))
        self.assertEqual(len(self.engine.positions), 1)

    def test_poll_does_not_reemit_same_bar(self):
        self.sched.poll_once()
        n_before = len(self.engine.positions)
        summary = self.sched.poll_once()  # same latest bar -> no new signal
        opened = [s for s in summary["signals"] if s["action"] == "paper_opened"]
        self.assertEqual(len(opened), 0)
        self.assertEqual(len(self.engine.positions), n_before)

    def test_catch_up_after_gap_evaluates_new_bars(self):
        # advance data source with one more bar; scheduler state still at old latest
        bars = s1_bars(41)
        self.ds.bars_by_key[("EURUSD", "D1")] = bars
        # reset state so both new bars are candidates
        self.state.set("last_bar|S1|EURUSD", str(1736121600 + 39 * 86400))
        summary = self.sched.poll_once()
        self.assertTrue(any(s["action"] == "paper_opened" for s in summary["signals"]))

    def test_scheduler_respects_benched_status(self):
        self.engine.strategy_status = {config.S1: "benched"}
        summary = self.sched.poll_once()
        self.assertTrue(all(s["action"] in ("bench_recorded", "duplicate")
                          for s in summary["signals"]))
        self.assertEqual(len(self.engine.positions), 0)

    def test_run_forever_respects_max_polls(self):
        lock = SingleInstanceLock(name="Local\\MTIS2_RunForever",
                                  lock_file=self.tmp / "run.lock")
        code = self.sched.run_forever(poll_seconds=0.01, max_polls=2, lock=lock)
        self.assertEqual(code, 0)
        self.assertFalse(lock.acquired)

    def test_single_instance_blocks_second_scheduler(self):
        lock1 = SingleInstanceLock(name="Local\\MTIS2_BlockTest",
                                   lock_file=self.tmp / "block.test")
        self.assertTrue(lock1.acquire())
        lock2 = SingleInstanceLock(name="Local\\MTIS2_BlockTest",
                                   lock_file=self.tmp / "block.test")
        self.assertFalse(lock2.acquire())
        lock1.release()


if __name__ == "__main__":
    unittest.main()
