"""MTIS2 journal storage built on the existing SQLite journal schema.

Additive-only: uses the legacy ``trades`` table (extended with new columns by
``TradeJournal._init_db``) and the new ``paper_signals`` table.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any, Dict, List, Optional

from . import config
from .models import Signal
from .risk import RiskDecision

try:  # project root is on sys.path when running from deriv-mtis
    from journal.trade_journal import TradeJournal
except Exception:  # pragma: no cover - import path fallback
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from journal.trade_journal import TradeJournal

UTC = dt.timezone.utc


def iso_utc(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(float(ts), UTC).isoformat()


class MTIS2Journal:
    def __init__(self, db_path: str | None = None, now: Optional[float] = None):
        self.db_path = str(db_path or config.JOURNAL_DB)
        self._now = now
        # Runs additive migrations on the existing journal (no data loss).
        TradeJournal(self.db_path)

    def _now_ts(self) -> float:
        return float(self._now) if self._now is not None else dt.datetime.now(UTC).timestamp()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    # -- paper signals -----------------------------------------------------
    def record_paper_signal(self, signal: Signal, status: str, reason: str = "",
                            mode: str = "paper",
                            detail: Optional[Dict[str, Any]] = None,
                            created_at: Optional[float] = None) -> bool:
        """Insert a paper signal row.  Returns False if the signal key exists."""
        ts = self._now_ts() if created_at is None else float(created_at)
        conn = self._connect()
        try:
            cur = conn.execute(
                """INSERT OR IGNORE INTO paper_signals
                   (created_at, signal_key, strategy, symbol, timeframe, direction,
                    signal_bar_time, signal_close_time, ref_close, status, reason,
                    mode, detail)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (iso_utc(ts), signal.key(), signal.strategy, signal.symbol,
                 signal.timeframe, signal.direction, iso_utc(signal.signal_bar_time),
                 iso_utc(signal.signal_close_time), signal.ref_close, status,
                 reason or "", mode,
                 json.dumps(detail, default=str) if detail is not None else None))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def update_paper_signal(self, signal_key: str, status: str,
                            reason: str = "",
                            detail: Optional[Dict[str, Any]] = None) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """UPDATE paper_signals SET status=?, reason=?,
                          detail=COALESCE(?, detail) WHERE signal_key=?""",
                (status, reason or "",
                 json.dumps(detail, default=str) if detail is not None else None,
                 signal_key))
            conn.commit()
        finally:
            conn.close()

    def get_paper_signals(self, strategy: Optional[str] = None,
                          symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        q = "SELECT * FROM paper_signals WHERE 1=1"
        params: List[Any] = []
        if strategy:
            q += " AND strategy=?"
            params.append(strategy)
        if symbol:
            q += " AND symbol=?"
            params.append(symbol)
        q += " ORDER BY id"
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute(q, params).fetchall()]
        finally:
            conn.close()

    # -- trades ------------------------------------------------------------
    def open_trade(self, signal: Signal, decision: RiskDecision,
                   spec_point: float, mode: str = "paper",
                   opened_at: Optional[float] = None,
                   position_id: Optional[int] = None,
                   news_status: str = "",
                   slippage_points: Optional[float] = None) -> int:
        """Insert an OPEN trade row; returns row id."""
        ts = self._now_ts() if opened_at is None else float(opened_at)
        spread_points = (decision.spread / spec_point) if (decision.spread is not None and spec_point) else None
        if slippage_points is None:
            slippage_points = ((decision.slippage / spec_point) if (decision.slippage is not None and spec_point) else None)
        conn = self._connect()
        try:
            cur = conn.execute(
                """INSERT INTO trades
                   (timestamp, instrument, strategy, direction, entry_price,
                    stop_loss, take_profit_1, signal_status, signal_timestamp,
                    timeframe, position_id, spread_at_entry, slippage,
                    risk_amount, news_status, signal_bar_time, mode, lot,
                    signal_key)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?,
                           ?, ?, ?, ?, ?)""",
                (iso_utc(ts), signal.symbol, signal.strategy, signal.direction,
                 decision.entry_price, decision.stop_loss, decision.take_profit,
                 iso_utc(signal.signal_close_time), signal.timeframe,
                 position_id, spread_points, slippage_points,
                 decision.risk_amount, news_status,
                 iso_utc(signal.signal_bar_time), mode,
                 decision.lot, signal.key()))
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    def close_trade(self, trade_id: int, exit_price: float, exit_ts: float,
                    exit_reason: str, pnl: float, commission: float,
                    swap: float, r_multiple: float) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """UPDATE trades SET pnl=?, exit_reason=?, exit_price=?, exit_time=?,
                          signal_status='CLOSED', commission=?, swap=?, r_multiple=?
                   WHERE id=?""",
                (float(pnl), exit_reason, float(exit_price), iso_utc(exit_ts),
                 float(commission), float(swap), float(r_multiple), int(trade_id)))
            conn.commit()
        finally:
            conn.close()

    def update_trade_stop(self, trade_id: int, new_stop: float) -> None:
        conn = self._connect()
        try:
            conn.execute("UPDATE trades SET stop_loss=? WHERE id=?",
                         (float(new_stop), int(trade_id)))
            conn.commit()
        finally:
            conn.close()

    def get_open_trades(self, mode: Optional[str] = None) -> List[Dict[str, Any]]:
        q = "SELECT * FROM trades WHERE signal_status='OPEN'"
        params: List[Any] = []
        if mode:
            q += " AND mode=?"
            params.append(mode)
        q += " ORDER BY id"
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute(q, params).fetchall()]
        finally:
            conn.close()

    def get_trades(self, mode: Optional[str] = None) -> List[Dict[str, Any]]:
        q = "SELECT * FROM trades WHERE 1=1"
        params: List[Any] = []
        if mode:
            q += " AND mode=?"
            params.append(mode)
        q += " ORDER BY id"
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute(q, params).fetchall()]
        finally:
            conn.close()

    def has_signal_trade(self, signal_key: str) -> bool:
        conn = self._connect()
        try:
            row = conn.execute("SELECT 1 FROM trades WHERE signal_key=? LIMIT 1",
                               (signal_key,)).fetchone()
            return row is not None
        finally:
            conn.close()
