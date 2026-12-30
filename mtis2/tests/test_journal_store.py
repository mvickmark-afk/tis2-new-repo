import datetime as dt
import sqlite3
import unittest

from mtis2 import config
from mtis2.journal_store import MTIS2Journal
from mtis2.models import Signal
from mtis2.risk import RiskDecision
from mtis2.tests.helpers import copy_live_journal, eurusd_spec, make_tmpdir


def s1_signal(symbol="EURUSD", direction="BUY") -> Signal:
    return Signal(
        strategy=config.S1, symbol=symbol, timeframe="D1", direction=direction,
        signal_bar_time=1736121600, signal_close_time=1736121600 + 86400,
        ref_close=1.10000, atr=0.0010, stop_atr_mult=2.0, tp_atr_mult=10.0,
    )


class TestJournalStore(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmpdir()
        self.db = copy_live_journal(self.tmp)
        self.journal = MTIS2Journal(self.db)

    def test_legacy_rows_preserved_and_column_count_grew(self):
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute("SELECT count(*) FROM trades").fetchone()[0]
            cols = [r[1] for r in conn.execute("PRAGMA table_info(trades)")]
        finally:
            conn.close()
        self.assertGreaterEqual(rows, 118, "legacy journal history must survive")
        for col in ("spread_at_entry", "slippage", "r_multiple", "risk_amount",
                    "commission", "swap", "news_status", "signal_bar_time",
                    "mode", "lot", "exit_price", "exit_time", "signal_key",
                    "position_id"):
            self.assertIn(col, cols)

    def test_record_and_update_paper_signal(self):
        sig = s1_signal("EURUSD", "BUY")
        ok = self.journal.record_paper_signal(sig, "evaluating", "", mode="paper")
        self.assertTrue(ok)
        ok2 = self.journal.record_paper_signal(sig, "evaluating", "", mode="paper")
        self.assertFalse(ok2, "signal key is unique")
        self.journal.update_paper_signal(sig.key(), "paper_opened", "", {"x": 1})
        rows = self.journal.get_paper_signals(config.S1, "EURUSD")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "paper_opened")
        self.assertEqual(rows[0]["detail"], '{"x": 1}')

    def test_open_and_close_trade(self):
        sig = s1_signal("EURUSD", "BUY")
        decision = RiskDecision(approved=True, lot=0.1, entry_price=1.10000,
                                stop_loss=1.09800, take_profit=1.11000,
                                risk_amount=20.0, slippage=0.00001, spread=0.0001)
        tid = self.journal.open_trade(sig, decision, spec_point=0.00001,
                                      mode="paper", opened_at=1736121600.0,
                                      news_status="clear", slippage_points=1.0)
        self.assertIsInstance(tid, int)
        open_rows = self.journal.get_open_trades(mode="paper")
        self.assertEqual(len(open_rows), 1)
        self.assertAlmostEqual(open_rows[0]["entry_price"], 1.10000)
        self.assertAlmostEqual(open_rows[0]["spread_at_entry"], 10.0)
        self.assertAlmostEqual(open_rows[0]["slippage"], 1.0)

        self.journal.close_trade(tid, 1.11000, 1736208000.0, "TP", 100.0,
                                 commission=0.0, swap=0.0, r_multiple=5.0)
        closed = self.journal.get_open_trades(mode="paper")
        self.assertEqual(len(closed), 0)
        all_trades = self.journal.get_trades(mode="paper")
        self.assertEqual(len(all_trades), 1)
        self.assertEqual(all_trades[0]["pnl"], 100.0)
        self.assertEqual(all_trades[0]["exit_reason"], "TP")
        self.assertEqual(all_trades[0]["r_multiple"], 5.0)
        self.assertEqual(all_trades[0]["signal_status"], "CLOSED")

    def test_update_trade_stop(self):
        sig = s1_signal("EURUSD", "BUY")
        decision = RiskDecision(approved=True, lot=0.1, entry_price=1.10000,
                                stop_loss=1.09800, take_profit=1.11000,
                                risk_amount=20.0)
        tid = self.journal.open_trade(sig, decision, spec_point=0.00001,
                                      mode="paper", opened_at=1736121600.0)
        self.journal.update_trade_stop(tid, 1.09900)
        row = self.journal.get_open_trades(mode="paper")[0]
        self.assertAlmostEqual(row["stop_loss"], 1.09900)

    def test_has_signal_trade(self):
        sig = s1_signal("EURUSD", "BUY")
        self.assertFalse(self.journal.has_signal_trade(sig.key()))
        decision = RiskDecision(approved=True, lot=0.1, entry_price=1.10000,
                                stop_loss=1.09800, take_profit=1.11000,
                                risk_amount=20.0)
        self.journal.open_trade(sig, decision, spec_point=0.00001,
                                mode="paper", opened_at=1736121600.0)
        self.assertTrue(self.journal.has_signal_trade(sig.key()))

    def test_paper_signals_indexes_and_legacy_untouched(self):
        conn = sqlite3.connect(self.db)
        try:
            tbls = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("paper_signals", tbls)
            self.assertIn("trades", tbls)
            idx = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='paper_signals'").fetchall()
            self.assertTrue(any("paper_signals" in str(i[0]) for i in idx))
            rows = conn.execute("SELECT count(*) FROM trades").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows, 118)

    def test_init_idempotent(self):
        MTIS2Journal(self.db)
        MTIS2Journal(self.db)
        rows = self.journal.get_trades(mode="paper")
        self.assertEqual(len(rows), 0)


if __name__ == "__main__":
    unittest.main()
