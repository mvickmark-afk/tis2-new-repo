"""Execution layer: paper trading engine (default) and gated demo orders.

Safety contract:
* ``PaperExecutionEngine`` never touches MT5 order APIs; it simulates fills and
  records everything in the journal.
* ``DemoOrderExecutor`` cannot even be constructed unless BOTH an explicit
  ``allow_demo_orders=True`` argument AND the written-approval flag file
  (``mtis2/DEMO_ORDER_APPROVAL.flag`` containing the approval phrase) exist.
  Until Phase 4/5 written approval, the flag file does not exist.
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import config
from .journal import default_commission, net_pnl, r_multiple
from .calendar import EconomicCalendar, NewsFilter
from .journal_store import MTIS2Journal
from .models import Bar, Signal
from .risk import (AccountState, PositionSnapshot, RiskDecision, RiskGate,
                   SymbolSpec, position_open_risk, slippage_for_spread)
from .strategies.daily_trend_breakout import DailyTrendBreakout
from .timeutils import to_london, utc_day

UTC = dt.timezone.utc
DEMO_APPROVAL_PHRASE = "APPROVED FOR DEMO ORDERS"


def demo_orders_approved(flag_path: Path = config.DEMO_APPROVAL_FLAG) -> bool:
    """True only if the explicit written-approval flag file is present/valid."""
    p = Path(flag_path)
    if not p.exists():
        return False
    try:
        return p.read_text(encoding="utf-8").strip() == DEMO_APPROVAL_PHRASE
    except Exception:
        return False


def _parse_iso(text: Optional[str]) -> Optional[float]:
    if not text:
        return None
    d = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=UTC)
    return d.timestamp()


@dataclass
class PaperPosition:
    trade_id: int
    strategy: str
    symbol: str
    timeframe: str
    direction: str
    lot: float
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_amount: float
    entry_ts: float
    signal_bar_time: Optional[int]
    risk_decision: Optional[Dict[str, Any]] = None

    @classmethod
    def from_journal_row(cls, row: Mapping[str, Any]) -> "PaperPosition":
        return cls(
            trade_id=int(row["id"]), strategy=str(row["strategy"]),
            symbol=str(row["instrument"]), timeframe=str(row.get("timeframe") or ""),
            direction=str(row["direction"]), lot=float(row.get("lot") or 0.0),
            entry_price=float(row["entry_price"]), stop_loss=float(row["stop_loss"]),
            take_profit=float(row["take_profit_1"]), risk_amount=float(row.get("risk_amount") or 0.0),
            entry_ts=float(_parse_iso(row.get("timestamp")) or 0.0),
            signal_bar_time=(int(_parse_iso(row.get("signal_bar_time")))
                             if row.get("signal_bar_time") else None),
        )


class PaperExecutionEngine:
    """Live-like paper broker: gates signals, opens/closes journaled paper trades."""

    def __init__(self, journal: MTIS2Journal, specs: Mapping[str, SymbolSpec],
                 calendar: Optional[EconomicCalendar] = None,
                 risk_gate: Optional[RiskGate] = None,
                 strategy_status: Optional[Mapping[str, str]] = None,
                 initial_balance: float = config.PAPER_INITIAL_BALANCE):
        self.journal = journal
        self.specs = dict(specs)
        self.calendar = calendar or EconomicCalendar(events=[], coverage=None)
        self.news_filter = NewsFilter(self.calendar)
        self.risk_gate = risk_gate or RiskGate()
        self.strategy_status = dict(strategy_status or config.STRATEGY_STATUS)
        self.initial_balance = float(initial_balance)
        self.positions: Dict[int, PaperPosition] = {}
        self.last_quotes: Dict[str, Tuple[float, float]] = {}
        self._load_open_positions()

    # -- state ------------------------------------------------------------
    def _load_open_positions(self) -> None:
        self.positions = {}
        for row in self.journal.get_open_trades(mode="paper"):
            try:
                pos = PaperPosition.from_journal_row(row)
            except Exception:
                continue
            self.positions[pos.trade_id] = pos

    def update_quote(self, symbol: str, bid: float, ask: float) -> None:
        self.last_quotes[symbol] = (float(bid), float(ask))

    def _paper_pnl_summary(self, now_ts: float) -> Tuple[float, float]:
        """Return (total_closed_pnl, closed_pnl_today_utc)."""
        today = utc_day(now_ts)
        total = 0.0
        today_pnl = 0.0
        for row in self.journal.get_trades(mode="paper"):
            if row.get("signal_status") != "CLOSED" or row.get("pnl") is None:
                continue
            pnl = float(row["pnl"])
            total += pnl
            exit_ts = _parse_iso(row.get("exit_time"))
            if exit_ts is not None and utc_day(exit_ts) == today:
                today_pnl += pnl
        return total, today_pnl

    def open_position_snapshots(self, quotes: Optional[Mapping[str, Tuple[float, float]]] = None
                                ) -> List[PositionSnapshot]:
        q = dict(self.last_quotes)
        if quotes:
            q.update({k: (float(v[0]), float(v[1])) for k, v in quotes.items()})
        out: List[PositionSnapshot] = []
        for pos in self.positions.values():
            spec = self.specs.get(pos.symbol)
            if spec is None:
                out.append(PositionSnapshot(pos.symbol, pos.direction, pos.strategy, 0.0,
                                            pos.lot, pos.entry_price, pos.stop_loss,
                                            pos.take_profit))
                continue
            bid, ask = q.get(pos.symbol, (pos.entry_price, pos.entry_price))
            risk = position_open_risk(pos.direction, pos.lot, pos.stop_loss, bid, ask, spec)
            out.append(PositionSnapshot(pos.symbol, pos.direction, pos.strategy, risk,
                                        pos.lot, pos.entry_price, pos.stop_loss,
                                        pos.take_profit))
        return out

    def account_state(self, now_ts: float,
                      quotes: Optional[Mapping[str, Tuple[float, float]]] = None) -> AccountState:
        total, today_pnl = self._paper_pnl_summary(now_ts)
        balance = self.initial_balance + total
        start_of_day = balance - today_pnl
        return AccountState(balance=balance, start_of_day_balance=start_of_day,
                            realized_pnl_today=today_pnl,
                            open_positions=self.open_position_snapshots(quotes))

    # -- signal handling ---------------------------------------------------
    def handle_signal(self, signal: Signal, now_ts: float, bid: float, ask: float,
                      spec: Optional[SymbolSpec] = None) -> Dict[str, Any]:
        """Process one closed-bar signal.  Returns an action dict."""
        status = self.strategy_status.get(signal.strategy, "benched")
        if status == "benched":
            inserted = self.journal.record_paper_signal(
                signal, status="bench_recorded", reason="strategy_benched",
                mode="bench", detail={"status": status}, created_at=now_ts)
            return {"action": "bench_recorded" if inserted else "duplicate",
                    "trade_id": None}
        # active strategy -> persistent idempotency guard first
        inserted = self.journal.record_paper_signal(
            signal, status="evaluating", reason="", mode="paper",
            created_at=now_ts)
        if not inserted:
            return {"action": "duplicate", "trade_id": None}

        allowed, news_status, news_reason = self.news_filter.check(
            signal.strategy, signal.symbol, signal.signal_close_time)
        if not allowed:
            self.journal.update_paper_signal(signal.key(), "skipped_news",
                                             news_reason,
                                             {"news_status": news_status})
            return {"action": "skipped_news", "reason": news_reason,
                    "news_status": news_status, "trade_id": None}

        spec = spec or self.specs.get(signal.symbol)
        if spec is None:
            self.journal.update_paper_signal(signal.key(), "skipped_risk",
                                             "missing_symbol_spec")
            return {"action": "skipped_risk", "reason": "missing_symbol_spec",
                    "trade_id": None}

        spread = float(ask) - float(bid)
        slippage = slippage_for_spread(spec, spread) if spread > 0 else 0.0
        self.update_quote(signal.symbol, bid, ask)
        account = self.account_state(now_ts, quotes={signal.symbol: (bid, ask)})
        decision = self.risk_gate.evaluate(signal, spec, bid, ask, account,
                                           slippage=slippage)
        if not decision.approved:
            self.journal.update_paper_signal(signal.key(), "skipped_risk",
                                             decision.reason, decision.to_dict())
            return {"action": "skipped_risk", "reason": decision.reason,
                    "message": decision.message, "decision": decision,
                    "trade_id": None}

        trade_id = self.journal.open_trade(
            signal, decision, spec.point, mode="paper", opened_at=now_ts,
            news_status=news_status, slippage_points=decision.slippage / spec.point)
        pos = PaperPosition(
            trade_id=trade_id, strategy=signal.strategy, symbol=signal.symbol,
            timeframe=signal.timeframe, direction=signal.direction,
            lot=float(decision.lot), entry_price=float(decision.entry_price),
            stop_loss=float(decision.stop_loss), take_profit=float(decision.take_profit),
            risk_amount=float(decision.risk_amount), entry_ts=float(now_ts),
            signal_bar_time=signal.signal_bar_time, risk_decision=decision.to_dict())
        self.positions[trade_id] = pos
        self.journal.update_paper_signal(signal.key(), "paper_opened", "",
                                         {"trade_id": trade_id,
                                          "risk_decision": decision.to_dict()})
        return {"action": "paper_opened", "trade_id": trade_id,
                "decision": decision}

    # -- position management ----------------------------------------------
    def _close_position(self, pos: PaperPosition, exit_price: float, exit_ts: float,
                        reason: str) -> Dict[str, Any]:
        spec = self.specs.get(pos.symbol)
        if spec is None:
            raise RuntimeError(f"missing symbol spec for {pos.symbol}")
        comm = default_commission(pos.lot)
        acct = net_pnl(pos.direction, pos.entry_price, exit_price, pos.lot, spec,
                       int(pos.entry_ts), int(exit_ts), commission=comm)
        r = r_multiple(acct["net"], pos.risk_amount)
        self.journal.close_trade(pos.trade_id, exit_price, exit_ts, reason,
                                 acct["net"], comm, acct["swap"], r)
        self.positions.pop(pos.trade_id, None)
        return {"trade_id": pos.trade_id, "exit_price": exit_price,
                "reason": reason, "pnl": acct["net"], "r_multiple": r,
                "swap": acct["swap"], "commission": comm}

    def on_tick(self, symbol: str, bid: float, ask: float, now_ts: float
                ) -> List[Dict[str, Any]]:
        """Manage open paper positions for one symbol on a new quote."""
        bid, ask = float(bid), float(ask)
        self.update_quote(symbol, bid, ask)
        closed: List[Dict[str, Any]] = []
        for pos in [p for p in self.positions.values() if p.symbol == symbol]:
            reason = None
            exit_price = None
            if pos.direction == "BUY":
                if bid <= pos.stop_loss:
                    reason, exit_price = "SL", bid
                elif bid >= pos.take_profit:
                    reason, exit_price = "TP", pos.take_profit
            else:
                if ask >= pos.stop_loss:
                    reason, exit_price = "SL", ask
                elif ask <= pos.take_profit:
                    reason, exit_price = "TP", pos.take_profit
            if reason is None and pos.strategy == config.S2:
                entry_lt = to_london(pos.entry_ts)
                now_lt = to_london(now_ts)
                if (now_lt.date() > entry_lt.date()
                        or (now_lt.date() == entry_lt.date()
                            and now_lt.time() >= config.S2_EXIT_TIME)):
                    reason = "TIME"
                    exit_price = bid if pos.direction == "BUY" else ask
            if reason is not None and exit_price is not None:
                closed.append(self._close_position(pos, exit_price, now_ts, reason))
        return closed

    def update_s1_trailing(self, symbol: str, bars: Sequence[Bar], closed_index: int) -> None:
        """Move S1 trailing stop after a D1 bar completes (only in favour)."""
        for pos in list(self.positions.values()):
            if pos.symbol != symbol or pos.strategy != config.S1:
                continue
            strat = DailyTrendBreakout(symbol)
            new_stop = strat.updated_trailing_stop(pos.direction, pos.stop_loss,
                                                   bars, closed_index)
            if abs(new_stop - pos.stop_loss) > 1e-12:
                pos.stop_loss = new_stop
                self.journal.update_trade_stop(pos.trade_id, new_stop)


class DemoOrderExecutor:
    """Demo-order path — locked unless written approval flag is present.

    Even with ``allow_demo_orders=True`` the flag file must contain the exact
    approval phrase.  Nothing in the default system instantiates this class.
    """

    def __init__(self, mt5_conn: Any, journal: MTIS2Journal,
                 specs: Mapping[str, SymbolSpec],
                 flag_path: Path = config.DEMO_APPROVAL_FLAG,
                 allow_demo_orders: bool = False,
                 mt5_module: Any = None):
        if not allow_demo_orders:
            raise PermissionError("demo orders disabled: allow_demo_orders is False")
        if not demo_orders_approved(flag_path):
            raise PermissionError(
                "demo orders disabled: written-approval flag missing or invalid")
        self.mt5_conn = mt5_conn
        self.journal = journal
        self.specs = dict(specs)
        self.flag_path = Path(flag_path)
        self._mt5_module = mt5_module
        self.risk_gate = RiskGate()

    @property
    def mt5(self):
        if self._mt5_module is None:
            import MetaTrader5 as mt5  # type: ignore
            self._mt5_module = mt5
        return self._mt5_module

    def execute_demo(self, signal: Signal, spec: SymbolSpec, bid: float, ask: float,
                     account: AccountState, now_ts: float,
                     news_status: str = "not_applicable") -> Dict[str, Any]:
        if not demo_orders_approved(self.flag_path):
            raise PermissionError("demo orders disabled: approval flag missing")
        decision = self.risk_gate.evaluate(signal, spec, bid, ask, account)
        if not decision.approved:
            return {"status": "rejected", "reason": decision.reason,
                    "message": decision.message, "decision": decision}
        mt5 = self.mt5
        order_type = mt5.ORDER_TYPE_BUY if signal.direction == "BUY" else mt5.ORDER_TYPE_SELL
        fm = int(getattr(spec, "filling_mode", 0) or 0)
        if fm & 1:
            filling = mt5.ORDER_FILLING_FOK
        elif fm & 2:
            filling = mt5.ORDER_FILLING_IOC
        else:
            filling = mt5.ORDER_FILLING_RETURN
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": signal.symbol,
            "volume": decision.lot,
            "type": order_type,
            "price": ask if signal.direction == "BUY" else bid,
            "sl": decision.stop_loss,
            "tp": decision.take_profit,
            "deviation": 20,
            "magic": config.MTIS_MAGIC,
            "comment": ("MTIS2_" + signal.strategy)[:26],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": filling,
        }
        result = self.mt5_conn.order_send(request)
        if not result or result.get("retcode") != getattr(mt5, "TRADE_RETCODE_DONE", 10009):
            return {"status": "rejected", "reason": "order_send_failed",
                    "broker_result": result, "decision": decision}
        ticket = int(result.get("ticket") or 0)
        trade_id = self.journal.open_trade(
            signal, decision, spec.point, mode="demo", opened_at=now_ts,
            position_id=ticket, news_status=news_status)
        return {"status": "executed", "trade_id": trade_id, "ticket": ticket,
                "broker_result": result, "decision": decision}
