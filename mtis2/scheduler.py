"""Single-process paper scheduler for MTIS2.

One scheduler process handles all three strategies and all symbols.  It is
restart-safe:
* a Windows named mutex (or exclusive lock file fallback) prevents two
  schedulers from running at once;
* every processed closed bar is tracked in ``mtis2_state.db`` so a restart
  does not re-emit old signals or duplicate paper orders;
* the journal's ``paper_signals.signal_key`` UNIQUE constraint and
  ``trades.signal_key`` unique index are a second idempotency layer.

The scheduler is paper-only by default.  It never instantiates
``DemoOrderExecutor`` unless both ``allow_demo_orders=True`` and the written
approval flag file exist (Phase 5 only).
"""
from __future__ import annotations

import datetime as dt
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import config
from .execution import PaperExecutionEngine, demo_orders_approved
from .models import Bar, Signal
from .strategies import make_strategy

UTC = dt.timezone.utc

# Closed-bar history the scheduler fetches each poll (enough warm-up for every
# indicator and for S2's 60-day range percentile).
SCHEDULER_FETCH_BARS = {
    config.S1: 120,
    config.S2: 12000,
    config.S3: 400,
}


# ---------------------------------------------------------------------------
# Single-instance lock
# ---------------------------------------------------------------------------
class SingleInstanceLock:
    """Cross-process mutex (Windows named mutex; lock file elsewhere)."""

    def __init__(self, name: str = "Local\\MTIS2_PaperScheduler",
                 lock_file: Optional[Path] = None):
        self.name = name
        self.lock_file = Path(lock_file) if lock_file else config.CACHE_DIR / "scheduler.lock"
        self._handle: Any = None
        self._file_fd: Optional[int] = None
        self.acquired = False

    def acquire(self) -> bool:
        if self.acquired:
            return True
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            handle = kernel32.CreateMutexW(None, False, self.name)
            err = ctypes.get_last_error()
            if not handle:
                return False
            if err == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                return False
            self._handle = handle
            self.acquired = True
            return True
        # Non-Windows test/fallback: exclusive lock file with pid.
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            self._file_fd = fd
            self.acquired = True
            return True
        except FileExistsError:
            return False

    def release(self) -> None:
        if not self.acquired:
            return
        if sys.platform == "win32" and self._handle is not None:
            import ctypes
            ctypes.WinDLL("kernel32").CloseHandle(self._handle)
            self._handle = None
        elif self._file_fd is not None:
            try:
                os.close(self._file_fd)
            except OSError:
                pass
            self._file_fd = None
            try:
                self.lock_file.unlink()
            except OSError:
                pass
        self.acquired = False

    def __enter__(self) -> "SingleInstanceLock":
        if not self.acquire():
            raise RuntimeError(f"scheduler lock already held: {self.name}")
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


# ---------------------------------------------------------------------------
# Persistent scheduler state
# ---------------------------------------------------------------------------
class SchedulerState:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or config.STATE_DB)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS scheduler_state (
                       key TEXT PRIMARY KEY,
                       value TEXT,
                       updated_at TEXT
                   )""")
            conn.commit()
        finally:
            conn.close()

    def get(self, key: str) -> Optional[str]:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        try:
            row = conn.execute("SELECT value FROM scheduler_state WHERE key=?",
                               (key,)).fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def set(self, key: str, value: str) -> None:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        try:
            conn.execute(
                """INSERT INTO scheduler_state(key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                                  updated_at=excluded.updated_at""",
                (key, str(value), dt.datetime.now(UTC).isoformat()))
            conn.commit()
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------
class PaperScheduler:
    """Polls closed bars and quotes; emits signals to the paper engine.

    ``data_source`` must provide ``get_closed_bars(symbol, timeframe, max_bars)``
    and ``get_tick(symbol)`` -> dict(time, bid, ask, ...).
    """

    def __init__(self, data_source: Any, engine: PaperExecutionEngine,
                 state: Optional[SchedulerState] = None,
                 strategies: Sequence[str] = config.STRATEGIES,
                 symbols_by_strategy: Optional[Mapping[str, Sequence[str]]] = None,
                 fetch_bars: Optional[Mapping[str, int]] = None,
                 now_fn: Optional[Callable[[], float]] = None):
        self.data_source = data_source
        self.engine = engine
        self.state = state or SchedulerState()
        self.journal = engine.journal
        self.strategies = list(strategies)
        self.symbols_by_strategy = {
            s: list((symbols_by_strategy or config.STRATEGY_SYMBOLS)[s])
            for s in self.strategies
        }
        self.fetch_bars = dict(fetch_bars or SCHEDULER_FETCH_BARS)
        self.now_fn = now_fn or (lambda: dt.datetime.now(UTC).timestamp())

    # -- helpers -----------------------------------------------------------
    def _state_key(self, strategy: str, symbol: str) -> str:
        return f"last_bar|{strategy}|{symbol}"

    def _price_for(self, symbol: str, now_ts: float) -> Optional[Tuple[float, float]]:
        tick = self.data_source.get_tick(symbol)
        if not tick or not tick.get("bid") or not tick.get("ask"):
            return None
        return float(tick["bid"]), float(tick["ask"])

    def _bars_for(self, symbol: str, timeframe: str) -> List[Bar]:
        bars = self.data_source.get_closed_bars(symbol, timeframe,
                                                max_bars=self.fetch_bars.get(timeframe))
        return list(bars) if bars else []

    # -- polling -----------------------------------------------------------
    def poll_once(self) -> Dict[str, Any]:
        """One full polling pass across every strategy/symbol and open trade."""
        summary: Dict[str, Any] = {"signals": [], "managed": [], "errors": [],
                                   "now_ts": self.now_fn()}

        # 1) Manage already-open paper positions on current quotes.
        open_rows = self.journal.get_open_trades(mode="paper")
        open_symbols = sorted({str(r["instrument"]) for r in open_rows})
        for symbol in open_symbols:
            quote = self._price_for(symbol, summary["now_ts"])
            if quote is None:
                continue
            bid, ask = quote
            closed = self.engine.on_tick(symbol, bid, ask, summary["now_ts"])
            if closed:
                summary["managed"].extend(closed)

        # 2) Trailing stops for open S1 positions once per new closed D1 bar.
        s1_positions = [p for p in self.engine.positions.values() if p.strategy == config.S1]
        for symbol in sorted({p.symbol for p in s1_positions}):
            try:
                bars = self._bars_for(symbol, "D1")
            except Exception as exc:
                summary["errors"].append(f"trail {symbol}: {exc}")
                continue
            if not bars:
                continue
            last_bar = bars[-1].time
            tkey = f"trailing|{symbol}"
            prev = self.state.get(tkey)
            if prev is None or int(prev) < last_bar:
                self.engine.update_s1_trailing(symbol, bars, len(bars) - 1)
                self.state.set(tkey, str(last_bar))

        # 3) Evaluate every strategy/symbol for newly closed bars.
        for strategy in self.strategies:
            timeframe = config.STRATEGY_TIMEFRAME[strategy]
            for symbol in self.symbols_by_strategy.get(strategy, []):
                try:
                    bars = self._bars_for(symbol, timeframe)
                    if not bars:
                        continue
                    latest = bars[-1].time
                    key = self._state_key(strategy, symbol)
                    prev_s = self.state.get(key)
                    strat = make_strategy(strategy, symbol)
                    strat.prepare(bars)
                    if prev_s is None:
                        # First run: evaluate only the most recent closed bar.
                        indices = [len(bars) - 1]
                    else:
                        prev = int(prev_s)
                        if latest <= prev:
                            continue
                        candidates = [i for i, b in enumerate(bars)
                                      if prev < b.time <= latest]
                        indices = candidates[-5:]  # bounded catch-up after downtime
                    for i in indices:
                        signal = strat.signal_at(bars, i)
                        if signal is None:
                            continue
                        quote = self._price_for(symbol, summary["now_ts"])
                        if quote is None:
                            summary["errors"].append(f"no quote for {symbol}")
                            continue
                        bid, ask = quote
                        # Paper timestamps use the signal bar close (deterministic)
                        event_ts = float(signal.signal_close_time)
                        if self.engine.strategy_status.get(strategy) == "benched":
                            result = self.engine.handle_signal(signal, event_ts, bid, ask)
                        else:
                            result = self.engine.handle_signal(signal, summary["now_ts"],
                                                               bid, ask)
                        summary["signals"].append({
                            "strategy": strategy, "symbol": symbol,
                            "signal_key": signal.key(),
                            "action": result.get("action"),
                            "reason": result.get("reason", ""),
                            "trade_id": result.get("trade_id"),
                        })
                    self.state.set(key, str(latest))
                except Exception as exc:  # keep scheduler alive; journal the error
                    summary["errors"].append(f"{strategy} {symbol}: {type(exc).__name__}: {exc}")
        return summary

    def run_forever(self, poll_seconds: float = 5.0,
                    lock: Optional[SingleInstanceLock] = None,
                    max_polls: Optional[int] = None,
                    stop_event: Optional[Any] = None) -> int:
        """Run the loop.  Returns process exit code (0 normal, 2 lock held)."""
        lock = lock or SingleInstanceLock()
        if not lock.acquire():
            print("another MTIS2 scheduler instance is already running", file=sys.stderr)
            return 2
        try:
            polls = 0
            while True:
                summary = self.poll_once()
                for err in summary["errors"]:
                    print(f"[mtis2] {err}", file=sys.stderr, flush=True)
                polls += 1
                if max_polls is not None and polls >= max_polls:
                    break
                if stop_event is not None and stop_event.is_set():
                    break
                time.sleep(max(0.05, poll_seconds))
        finally:
            lock.release()
        return 0

    # -- demo-order guard --------------------------------------------------
    def allow_demo_orders_enabled(self) -> bool:
        return demo_orders_approved()
