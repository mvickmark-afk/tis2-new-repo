"""Event-driven, portfolio-level backtester for MTIS2 (Phase 3 engine).

Honesty rules implemented here (mandate):
* Signals are evaluated on closed bars only; entries fill at the NEXT bar's
  open plus half-spread and adverse slippage.
* Every order goes through the same shared ``RiskGate`` used in paper/live
  execution (0.25 % risk, spread <= 10 % of stop, min RR, max 5 open, 1 per
  symbol, 2 per currency, shared daily 2 % loss budget).
* If SL and TP are both touched inside one bar, the bar is counted as a LOSS
  (SL priority).
* Costs: per-symbol fixed spread (optionally +50 % stress), adverse slippage
  = max(10 % of spread, 1 point) on market/SL entries and exits, commission
  from config, and overnight swap from live symbol specs (triple swap on the
  broker's rollover3day).
* S1 trailing stop (lowest low / highest high of last 10 completed D1 bars,
  only in the trade's favour) is applied at each D1 close for the next bar.
* S2 positions are force-closed at 16:00 Europe/London.
* S2/S3 signals are checked against the historical MQL5 high-impact calendar
  (+/- 30 minutes, pair currencies); missing calendar coverage blocks the
  signal (fail-closed).
* Untouched out-of-sample window: the caller passes ``start_ts``/``end_ts``.
  Indicator warm-up always uses the full history; only events inside the
  window are simulated.

The random-entry benchmark reuses this exact engine with the same signal
timestamps and the same risk/cost rules but random trade direction.
"""
from __future__ import annotations

import datetime as dt
import math
import random
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import config
from .calendar import EconomicCalendar, NewsFilter
from .journal import default_commission, net_pnl, r_multiple
from .models import Bar, Signal, direction_sign, with_direction
from .risk import (AccountState, PositionSnapshot, RiskGate, SymbolSpec,
                   fixed_spread_price, position_open_risk, slippage_for_spread)
from .strategies import make_strategy
from .timeutils import to_london, utc_day

UTC = dt.timezone.utc
TF_RANK = {"M15": 0, "H1": 1, "D1": 2}


@dataclass
class BacktestTrade:
    strategy: str
    symbol: str
    direction: str
    signal_bar_time: int
    signal_close_time: int
    entry_time: int
    exit_time: int
    entry_price: float
    exit_price: float
    lot: float
    risk_amount: float
    spread: float
    slippage: float
    commission: float
    swap: float
    gross_pnl: float
    net_pnl: float
    r_multiple: float
    exit_reason: str
    news_status: str = ""
    initial_stop: float = 0.0
    final_stop: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        d = dict(self.__dict__)
        d["entry_time_utc"] = dt.datetime.fromtimestamp(self.entry_time, UTC).isoformat()
        d["exit_time_utc"] = dt.datetime.fromtimestamp(self.exit_time, UTC).isoformat()
        return d


@dataclass
class _PendingEntry:
    signal: Signal
    news_status: str


@dataclass
class _OpenPosition:
    strategy: str
    symbol: str
    timeframe: str
    direction: str
    lot: float
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_amount: float
    spread: float
    slippage: float
    entry_ts: int
    entry_bar_index: int
    signal_bar_time: int
    signal_close_time: int
    news_status: str
    initial_stop: float


class BacktestEngine:
    def __init__(self, bars_by_key: Mapping[Tuple[str, str], Sequence[Bar]],
                 specs: Mapping[str, SymbolSpec],
                 calendar: Optional[EconomicCalendar] = None,
                 strategies: Sequence[str] = config.STRATEGIES,
                 start_ts: Optional[float] = None,
                 end_ts: Optional[float] = None,
                 initial_balance: float = config.PAPER_INITIAL_BALANCE,
                 spread_stress: bool = False,
                 risk_gate: Optional[RiskGate] = None,
                 randomize: Optional[random.Random] = None):
        self.bars_by_key = {k: list(v) for k, v in bars_by_key.items()}
        self.specs = dict(specs)
        self.calendar = calendar if calendar is not None else EconomicCalendar(
            events=[], coverage=None)
        self.news_filter = NewsFilter(self.calendar)
        self.strategies = [s for s in strategies if s in config.STRATEGY_SYMBOLS]
        self.start_ts = None if start_ts is None else float(start_ts)
        self.end_ts = None if end_ts is None else float(end_ts)
        self.initial_balance = float(initial_balance)
        self.spread_stress = bool(spread_stress)
        self.risk_gate = risk_gate or RiskGate()
        self.randomize = randomize

    # -- specs -------------------------------------------------------------
    def _eff_spec(self, symbol: str) -> SymbolSpec:
        spec = self.specs[symbol]
        if not self.spread_stress:
            return spec
        return replace(spec, spread_points=spec.spread_points * config.SPREAD_STRESS_MULT)

    def _spread(self, symbol: str) -> float:
        return fixed_spread_price(self.specs[symbol], self.spread_stress)

    # -- preparation -------------------------------------------------------
    def _prepare_series(self) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """Return series info keyed by (strategy, symbol)."""
        out: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for strategy in self.strategies:
            tf = config.STRATEGY_TIMEFRAME[strategy]
            for symbol in config.STRATEGY_SYMBOLS[strategy]:
                if symbol not in self.specs and strategy not in out:
                    # only fail when this series actually has data to run
                    pass
                bars = self.bars_by_key.get((symbol, tf))
                if not bars:
                    continue
                if symbol not in self.specs:
                    raise ValueError(f"missing symbol spec for {symbol}")
                strat = make_strategy(strategy, symbol)
                strat.prepare(bars)
                sig_map: Dict[int, Signal] = {}
                for i, b in enumerate(bars):
                    s = strat.signal_at(bars, i)
                    if s is None:
                        continue
                    if self.randomize is not None:
                        new_dir = self.randomize.choice(("BUY", "SELL"))
                        s = with_direction(s, new_dir)
                    sig_map[i] = s
                out[(strategy, symbol)] = {
                    "strategy": strategy, "symbol": symbol, "timeframe": tf,
                    "bars": bars, "tf_sec": config.TIMEFRAME_SECONDS[tf],
                    "signals": sig_map, "strat": strat,
                }
        return out

    # -- main simulation ---------------------------------------------------
    def run(self) -> Dict[str, Any]:
        series = self._prepare_series()
        events: List[Tuple[int, int, str, str, int]] = []
        for (strategy, symbol), info in series.items():
            tf_sec = info["tf_sec"]
            for i, b in enumerate(info["bars"]):
                close_t = b.time + tf_sec
                if self.start_ts is not None and close_t < self.start_ts:
                    continue
                if self.end_ts is not None and close_t > self.end_ts:
                    continue
                events.append((close_t, TF_RANK[info["timeframe"]], symbol, strategy, i))
        events.sort(key=lambda e: (e[0], e[1], e[2], e[3], e[4]))

        balance = self.initial_balance
        sod_balance = self.initial_balance
        realized_today = 0.0
        current_day: Optional[dt.date] = None
        last_mid: Dict[str, float] = {}
        last_close: Dict[Tuple[str, str], Tuple[float, int]] = {}
        positions: List[_OpenPosition] = []
        pending: Dict[Tuple[str, str, int], List[_PendingEntry]] = {}
        trades: List[BacktestTrade] = []
        skipped: Dict[str, int] = {}
        signals_emitted = 0
        currency_events = 0

        def skip(reason: str) -> None:
            skipped[reason] = skipped.get(reason, 0) + 1

        def account_state(mid_override: Optional[Dict[str, float]] = None) -> AccountState:
            snaps: List[PositionSnapshot] = []
            for p in positions:
                spec = self._eff_spec(p.symbol)
                mid = (mid_override or {}).get(p.symbol, last_mid.get(p.symbol, p.entry_price))
                s = self._spread(p.symbol)
                bid = mid - s / 2.0
                ask = mid + s / 2.0
                risk = position_open_risk(p.direction, p.lot, p.stop_loss, bid, ask, spec)
                snaps.append(PositionSnapshot(p.symbol, p.direction, p.strategy, risk,
                                             p.lot, p.entry_price, p.stop_loss,
                                             p.take_profit))
            return AccountState(balance=balance, start_of_day_balance=sod_balance,
                                realized_pnl_today=realized_today, open_positions=snaps)

        def close_position(p: _OpenPosition, exit_price: float, exit_ts: int,
                           reason: str, event_day: dt.date) -> None:
            nonlocal balance, realized_today
            spec = self.specs[p.symbol]
            comm = default_commission(p.lot)
            acct = net_pnl(p.direction, p.entry_price, exit_price, p.lot, spec,
                           int(p.entry_ts), int(exit_ts), commission=comm)
            r = r_multiple(acct["net"], p.risk_amount)
            trades.append(BacktestTrade(
                strategy=p.strategy, symbol=p.symbol, direction=p.direction,
                signal_bar_time=p.signal_bar_time,
                signal_close_time=p.signal_close_time,
                entry_time=p.entry_ts, exit_time=int(exit_ts),
                entry_price=p.entry_price, exit_price=float(exit_price),
                lot=p.lot, risk_amount=p.risk_amount, spread=p.spread,
                slippage=p.slippage, commission=comm, swap=acct["swap"],
                gross_pnl=acct["gross"], net_pnl=acct["net"], r_multiple=r,
                exit_reason=reason, news_status=p.news_status,
                initial_stop=p.initial_stop, final_stop=p.stop_loss,
            ))
            balance += acct["net"]
            if utc_day(exit_ts) == event_day:
                realized_today += acct["net"]
            if p in positions:
                positions.remove(p)

        for close_t, _rank, symbol, strategy, idx in events:
            info = series[(strategy, symbol)]
            bars: List[Bar] = info["bars"]
            tf_sec: int = info["tf_sec"]
            bar = bars[idx]
            day = utc_day(close_t)
            if current_day is None:
                current_day = day
                sod_balance = balance
                realized_today = 0.0
            elif day != current_day:
                current_day = day
                sod_balance = balance
                realized_today = 0.0
            last_close[(strategy, symbol)] = (bar.close, close_t)

            # ---- A) entries at this bar's open ---------------------------
            key = (strategy, symbol, idx)
            entries = pending.pop(key, [])
            for pe in entries:
                sig = pe.signal
                spec = self._eff_spec(symbol)
                s = self._spread(symbol)
                mid = float(bar.open)
                bid, ask = mid - s / 2.0, mid + s / 2.0
                slip = slippage_for_spread(spec, s)
                acct = account_state(mid_override={symbol: mid})
                decision = self.risk_gate.evaluate(sig, spec, bid, ask, acct, slippage=slip)
                if not decision.approved:
                    skip(f"{strategy}:{decision.reason}")
                    continue
                pos = _OpenPosition(
                    strategy=strategy, symbol=symbol, timeframe=info["timeframe"],
                    direction=sig.direction, lot=float(decision.lot),
                    entry_price=float(decision.entry_price),
                    stop_loss=float(decision.stop_loss),
                    take_profit=float(decision.take_profit),
                    risk_amount=float(decision.risk_amount),
                    spread=s, slippage=slip, entry_ts=int(bar.time),
                    entry_bar_index=idx, signal_bar_time=int(sig.signal_bar_time),
                    signal_close_time=int(sig.signal_close_time),
                    news_status=pe.news_status,
                    initial_stop=float(decision.stop_loss),
                )
                positions.append(pos)

            # ---- B) manage positions in this series on this bar ----------
            s = self._spread(symbol)
            slip = slippage_for_spread(self._eff_spec(symbol), s)
            bid_open, ask_open = bar.open - s / 2.0, bar.open + s / 2.0
            bid_close, ask_close = bar.close - s / 2.0, bar.close + s / 2.0
            bid_low, bid_high = bar.low - s / 2.0, bar.high - s / 2.0
            ask_low, ask_high = bar.low + s / 2.0, bar.high + s / 2.0
            series_positions = [p for p in positions
                                if p.strategy == strategy and p.symbol == symbol
                                and p.entry_bar_index <= idx]
            for p in series_positions:
                if p not in positions:
                    continue
                exit_price: Optional[float] = None
                exit_ts: Optional[int] = None
                reason = ""
                if p.direction == "BUY":
                    stop_hit = bid_low <= p.stop_loss
                    tp_hit = bid_high >= p.take_profit
                    if stop_hit:  # SL priority when both touched in one bar
                        gapped = bid_open <= p.stop_loss
                        base = min(p.stop_loss, bid_open) if gapped else p.stop_loss
                        exit_price = base - slip
                        exit_ts = int(bar.time) if gapped else int(close_t)
                        reason = "SL"
                    elif tp_hit:
                        exit_price = p.take_profit
                        exit_ts = int(close_t)
                        reason = "TP"
                else:
                    stop_hit = ask_high >= p.stop_loss
                    tp_hit = ask_low <= p.take_profit
                    if stop_hit:
                        gapped = ask_open >= p.stop_loss
                        base = max(p.stop_loss, ask_open) if gapped else p.stop_loss
                        exit_price = base + slip
                        exit_ts = int(bar.time) if gapped else int(close_t)
                        reason = "SL"
                    elif tp_hit:
                        exit_price = p.take_profit
                        exit_ts = int(close_t)
                        reason = "TP"
                # S2 forced 16:00 Europe/London exit
                if exit_price is None and p.strategy == config.S2:
                    entry_date = to_london(p.entry_ts).date()
                    open_lt = to_london(bar.time)
                    close_lt = to_london(bar.time + tf_sec)
                    if (open_lt.date() > entry_date
                            or (open_lt.date() == entry_date
                                and open_lt.time() >= config.S2_EXIT_TIME)):
                        if p.direction == "BUY":
                            exit_price = bid_open - slip
                        else:
                            exit_price = ask_open + slip
                        exit_ts = int(bar.time)
                        reason = "TIME"
                    elif (close_lt.date() > entry_date
                          or (close_lt.date() == entry_date
                              and close_lt.time() >= config.S2_EXIT_TIME)):
                        if p.direction == "BUY":
                            exit_price = bid_close - slip
                        else:
                            exit_price = ask_close + slip
                        exit_ts = int(close_t)
                        reason = "TIME"
                if exit_price is not None and exit_ts is not None:
                    close_position(p, float(exit_price), int(exit_ts), reason, day)

            # S1 trailing stop after the D1 bar has completed (in favour only)
            for p in [q for q in positions
                      if q.strategy == config.S1 and q.symbol == symbol
                      and q.entry_bar_index <= idx]:
                new_stop = info["strat"].updated_trailing_stop(
                    p.direction, p.stop_loss, bars, idx)
                new_stop = round(float(new_stop), self.specs[symbol].digits)
                if p.direction == "BUY" and new_stop > p.stop_loss:
                    p.stop_loss = new_stop
                elif p.direction == "SELL" and new_stop < p.stop_loss:
                    p.stop_loss = new_stop

            last_mid[symbol] = bar.close

            # ---- C) signals at this bar's close --------------------------
            sig = info["signals"].get(idx)
            if sig is not None:
                sig_close = int(sig.signal_close_time)
                in_window = ((self.start_ts is None or sig_close >= self.start_ts)
                             and (self.end_ts is None or sig_close <= self.end_ts))
                if in_window:
                    signals_emitted += 1
                    if idx + 1 >= len(bars):
                        skip(f"{strategy}:no_next_bar")
                        continue
                    next_bar = bars[idx + 1]
                    next_close_t = next_bar.time + tf_sec
                    if self.end_ts is not None and next_close_t > self.end_ts:
                        skip(f"{strategy}:entry_bar_outside_window")
                        continue
                    allowed, news_status, news_reason = self.news_filter.check(
                        strategy, symbol, sig_close)
                    if not allowed:
                        skip(f"{strategy}:news_{news_status}")
                        continue
                    pending.setdefault((strategy, symbol, idx + 1), []).append(
                        _PendingEntry(sig, news_status))

        # ---- End: mark-to-market close of anything still open ------------
        for p in list(positions):
            mid_entry = last_close.get((p.strategy, p.symbol))
            if mid_entry is None:
                continue
            mid, ts = mid_entry
            s = self._spread(p.symbol)
            slip = slippage_for_spread(self._eff_spec(p.symbol), s)
            if p.direction == "BUY":
                exit_price = mid - s / 2.0 - slip
            else:
                exit_price = mid + s / 2.0 + slip
            close_position(p, exit_price, int(ts), "END", utc_day(ts))

        # Pending entries never reached (should not happen inside window)
        for (st, sym, _i), lst in pending.items():
            for _ in lst:
                skip(f"{st}:entry_not_reached")

        metrics = compute_metrics(trades, self.initial_balance)
        return {
            "trades": trades,
            "metrics": metrics,
            "skipped": skipped,
            "signals_emitted": signals_emitted,
            "ending_balance": balance,
            "starting_balance": self.initial_balance,
            "spread_stress": self.spread_stress,
            "randomized": self.randomize is not None,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
        }


# ---------------------------------------------------------------------------
# Metrics / pass criteria
# ---------------------------------------------------------------------------
def _max_drawdown(equity: Sequence[float], initial: float) -> Tuple[float, float]:
    peak = float(initial)
    max_dd = 0.0
    for v in equity:
        peak = max(peak, v)
        dd = peak - v
        if dd > max_dd:
            max_dd = dd
    max_dd_pct = (max_dd / peak * 100.0) if peak > 0 else 0.0
    return max_dd, max_dd_pct


def compute_metrics(trades: Sequence[BacktestTrade],
                    initial_balance: float) -> Dict[str, Any]:
    n = len(trades)
    ordered = sorted(trades, key=lambda t: (t.exit_time, t.entry_time, t.symbol, t.strategy))
    net = [float(t.net_pnl) for t in ordered]
    wins = [x for x in net if x > 0]
    losses = [x for x in net if x < 0]
    gp = sum(wins)
    gl = -sum(losses)
    equity: List[float] = []
    eq = float(initial_balance)
    for x in net:
        eq += x
        equity.append(eq)
    max_dd, max_dd_pct = _max_drawdown(equity, initial_balance)
    pf: Optional[float]
    if gl > 0:
        pf = gp / gl
    elif gp > 0:
        pf = float("inf")
    else:
        pf = None
    total_r = sum(float(t.r_multiple) for t in ordered)

    def group(key_fn) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for t in ordered:
            k = str(key_fn(t))
            g = out.setdefault(k, {"trades": 0, "net": 0.0, "gross_profit": 0.0,
                                   "gross_loss": 0.0})
            g["trades"] += 1
            g["net"] += t.net_pnl
            if t.net_pnl > 0:
                g["gross_profit"] += t.net_pnl
            elif t.net_pnl < 0:
                g["gross_loss"] += -t.net_pnl
        for g in out.values():
            g["profit_factor"] = (g["gross_profit"] / g["gross_loss"]
                                  if g["gross_loss"] > 0 else None)
            g["net"] = round(g["net"], 2)
            g["gross_profit"] = round(g["gross_profit"], 2)
            g["gross_loss"] = round(g["gross_loss"], 2)
        return out

    by_symbol = group(lambda t: t.symbol)
    by_year = group(lambda t: dt.datetime.fromtimestamp(t.exit_time, UTC).year)
    by_strategy = group(lambda t: t.strategy)
    by_exit = group(lambda t: t.exit_reason)

    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": n - len(wins) - len(losses),
        "win_rate": (len(wins) / n) if n else 0.0,
        "gross_profit": round(gp, 2),
        "gross_loss": round(gl, 2),
        "net_profit": round(sum(net), 2),
        "profit_factor": (round(pf, 4) if pf is not None and math.isfinite(pf) else pf),
        "avg_r": (total_r / n) if n else 0.0,
        "total_r": total_r,
        "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": max_dd_pct,
        "ending_balance": round(float(initial_balance) + sum(net), 2),
        "by_symbol": by_symbol,
        "by_year": by_year,
        "by_strategy": by_strategy,
        "by_exit_reason": by_exit,
    }


def concentration_checks(metrics: Mapping[str, Any]) -> Dict[str, Any]:
    """Check that no single pair or year provides most of the profit."""
    net = float(metrics.get("net_profit", 0.0))
    by_symbol = metrics.get("by_symbol", {})
    by_year = metrics.get("by_year", {})
    if net <= 0:
        return {"passed": False, "reason": "not profitable",
                "best_symbol": None, "best_symbol_share": None,
                "best_year": None, "best_year_share": None,
                "net_ex_best_symbol": None, "net_ex_best_year": None}
    best_sym_net = max((v["net"] for v in by_symbol.values()), default=0.0)
    best_year_net = max((v["net"] for v in by_year.values()), default=0.0)
    best_sym = max(by_symbol.items(), key=lambda kv: kv[1]["net"])[0] if by_symbol else None
    best_year = max(by_year.items(), key=lambda kv: kv[1]["net"])[0] if by_year else None
    # Removing the best pair/year entirely must still leave positive profit.
    rem_sym = sum(v["net"] for k, v in by_symbol.items() if k != best_sym)
    rem_year = sum(v["net"] for k, v in by_year.items() if k != best_year)
    share_sym = best_sym_net / net if net > 0 else 0.0
    share_year = best_year_net / net if net > 0 else 0.0
    passed = (rem_sym > 0 and rem_year > 0
              and share_sym < 0.5 and share_year < 0.5)
    return {
        "passed": passed,
        "best_symbol": best_sym, "best_symbol_share": share_sym,
        "best_year": best_year, "best_year_share": share_year,
        "net_ex_best_symbol": round(rem_sym, 2),
        "net_ex_best_year": round(rem_year, 2),
    }


def evaluate_pass_criteria(result: Mapping[str, Any],
                           stress_result: Optional[Mapping[str, Any]] = None,
                           random_result: Optional[Mapping[str, Any]] = None,
                           min_trades: int = 200) -> Dict[str, Any]:
    """Apply the Phase 3 pass criteria (all must hold, out-of-sample)."""
    m = result["metrics"]
    n = int(m["trades"])
    insufficient = n < min_trades
    pf = m.get("profit_factor")
    net = float(m.get("net_profit", 0.0))
    checks: Dict[str, Any] = {
        "sufficient_trades": (not insufficient),
        "trades": n,
    }
    checks["profitable_after_costs"] = bool(net > 0 and pf is not None and pf >= 1.2)
    if stress_result is not None:
        sm = stress_result["metrics"]
        spf = sm.get("profit_factor")
        checks["profitable_spread_plus_50"] = bool(
            float(sm.get("net_profit", 0.0)) > 0 and spf is not None and spf >= 1.2)
    else:
        checks["profitable_spread_plus_50"] = False
    if random_result is not None:
        net_p95 = float(random_result.get("net_p95", float("nan")))
        pf_med = random_result.get("pf_median")
        better = bool(net > net_p95 and pf is not None
                      and (pf_med is None or pf > pf_med))
        checks["better_than_random"] = better
    else:
        checks["better_than_random"] = False
    checks["max_drawdown_under_10pct"] = bool(float(m.get("max_drawdown_pct", 100.0)) < 10.0)
    conc = concentration_checks(m)
    checks["not_concentrated"] = bool(conc["passed"])
    passed = all(v for k, v in checks.items()
                 if isinstance(v, bool))
    return {
        "passed": bool(passed and not insufficient),
        "insufficient_evidence": insufficient,
        "checks": checks,
        "concentration": conc,
    }


def run_backtest(bars_by_key: Mapping[Tuple[str, str], Sequence[Bar]],
                 specs: Mapping[str, SymbolSpec],
                 calendar: Optional[EconomicCalendar] = None,
                 strategies: Sequence[str] = config.STRATEGIES,
                 start_ts: Optional[float] = None,
                 end_ts: Optional[float] = None,
                 initial_balance: float = config.PAPER_INITIAL_BALANCE,
                 spread_stress: bool = False,
                 randomize: Optional[random.Random] = None) -> Dict[str, Any]:
    engine = BacktestEngine(bars_by_key, specs, calendar=calendar,
                            strategies=strategies, start_ts=start_ts,
                            end_ts=end_ts, initial_balance=initial_balance,
                            spread_stress=spread_stress, randomize=randomize)
    return engine.run()


def run_random_benchmark(bars_by_key: Mapping[Tuple[str, str], Sequence[Bar]],
                         specs: Mapping[str, SymbolSpec],
                         calendar: Optional[EconomicCalendar] = None,
                         strategies: Sequence[str] = config.STRATEGIES,
                         seeds: Iterable[int] = range(100),
                         **kwargs: Any) -> Dict[str, Any]:
    """Random-direction runs at the same signal times with identical exits/costs."""
    nets: List[float] = []
    pfs: List[float] = []
    trade_counts: List[int] = []
    for seed in seeds:
        res = run_backtest(bars_by_key, specs, calendar=calendar,
                           strategies=strategies, randomize=random.Random(seed),
                           **kwargs)
        m = res["metrics"]
        nets.append(float(m["net_profit"]))
        if m.get("profit_factor") is not None and math.isfinite(float(m["profit_factor"])):
            pfs.append(float(m["profit_factor"]))
        trade_counts.append(int(m["trades"]))

    def pct(values: Sequence[float], p: float) -> Optional[float]:
        if not values:
            return None
        data = sorted(values)
        if len(data) == 1:
            return data[0]
        rank = (len(data) - 1) * p / 100.0
        lo, hi = int(math.floor(rank)), int(math.ceil(rank))
        return data[lo] + (data[hi] - data[lo]) * (rank - lo)

    profitable = sum(1 for x in nets if x > 0)
    return {
        "runs": len(nets),
        "trades_mean": (sum(trade_counts) / len(trade_counts)) if trade_counts else 0.0,
        "net_mean": sum(nets) / len(nets) if nets else 0.0,
        "net_median": pct(nets, 50.0),
        "net_p5": pct(nets, 5.0),
        "net_p95": pct(nets, 95.0),
        "net_min": min(nets) if nets else None,
        "net_max": max(nets) if nets else None,
        "pf_median": pct(pfs, 50.0),
        "pf_p5": pct(pfs, 5.0),
        "pf_p95": pct(pfs, 95.0),
        "pct_runs_profitable": (100.0 * profitable / len(nets)) if nets else 0.0,
        "nets": nets,
    }
