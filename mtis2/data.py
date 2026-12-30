"""Market data access, bounded MT5 fetching and local caching for MTIS2.

Broker timestamps on Deriv-MT5 are UTC (verified empirically; see config).
All helpers operated on closed bars only; the currently forming bar is removed
using the latest quote time.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import config
from .models import Bar
from .risk import SymbolSpec

UTC = dt.timezone.utc
TERMINAL_PATH = r"C:\Program Files\MetaTrader 5 Terminal\terminal64.exe"

# Verified safe depth / chunk sizes (read-only probes on 2026-12-30).
TIMEFRAME_MAX_BARS = {"D1": 4000, "H1": 45000, "M15": 80000}
TIMEFRAME_CHUNK_BARS = {"D1": 1000, "H1": 5000, "M15": 10000}

TF_ATTR = {"D1": "TIMEFRAME_D1", "H1": "TIMEFRAME_H1", "M15": "TIMEFRAME_M15"}


# ---------------------------------------------------------------------------
# Timeframe / bar helpers
# ---------------------------------------------------------------------------
def timeframe_seconds(timeframe: str) -> int:
    try:
        return config.TIMEFRAME_SECONDS[timeframe]
    except KeyError:
        raise ValueError(f"unsupported timeframe {timeframe!r}") from None


def iso_utc(ts: Optional[int]) -> Optional[str]:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(int(ts), UTC).isoformat()


def parse_iso_utc(text: str) -> int:
    d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=UTC)
    return int(d.timestamp())


def drop_unclosed_bars(bars: Sequence[Bar], tf_seconds: int,
                       ref_time: float) -> List[Bar]:
    """Keep only bars whose close time <= ref_time."""
    return [b for b in bars if b.time + tf_seconds <= ref_time]


def normalize_bars(bars: Iterable[Bar]) -> Tuple[List[Bar], int]:
    """Sort by time, drop duplicates and invalid OHLC bars.

    Returns (clean_bars, dropped_invalid_count).
    """
    by_time: Dict[int, Bar] = {}
    invalid = 0
    for b in bars:
        o, h, l, c = float(b.open), float(b.high), float(b.low), float(b.close)
        if not all(v > 0 for v in (o, h, l, c)):
            invalid += 1
            continue
        if h < max(o, c) or l > min(o, c) or h < l:
            invalid += 1
            continue
        by_time[int(b.time)] = Bar(int(b.time), o, h, l, c, float(b.volume or 0.0))
    return [by_time[t] for t in sorted(by_time)], invalid


def merge_bars(old: Sequence[Bar], new: Sequence[Bar]) -> List[Bar]:
    by_time: Dict[int, Bar] = {b.time: b for b in old}
    for b in new:
        by_time[b.time] = b
    bars, _ = normalize_bars(by_time.values())
    return bars


def bars_hash(bars: Sequence[Bar]) -> str:
    h = hashlib.sha256()
    for b in bars:
        h.update(f"{b.time},{b.open:.10g},{b.high:.10g},{b.low:.10g},{b.close:.10g},{b.volume:.10g}\n".encode())
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def cache_csv_path(symbol: str, timeframe: str, out_dir: Path = config.BARS_DIR) -> Path:
    return Path(out_dir) / f"{symbol}_{timeframe}.csv"


def cache_manifest_path(symbol: str, timeframe: str, out_dir: Path = config.BARS_DIR) -> Path:
    return Path(out_dir) / f"{symbol}_{timeframe}.json"


def write_cache(symbol: str, timeframe: str, bars: Sequence[Bar],
                out_dir: Path = config.BARS_DIR,
                extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = cache_csv_path(symbol, timeframe, out_dir)
    man_path = cache_manifest_path(symbol, timeframe, out_dir)
    tmp = csv_path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        for b in bars:
            w.writerow([b.time, repr(b.open), repr(b.high), repr(b.low),
                        repr(b.close), repr(b.volume)])
    tmp.replace(csv_path)
    manifest = {
        "symbol": symbol,
        "timeframe": timeframe,
        "timeframe_seconds": timeframe_seconds(timeframe),
        "count": len(bars),
        "first_bar_utc": iso_utc(bars[0].time) if bars else None,
        "last_bar_utc": iso_utc(bars[-1].time) if bars else None,
        "sha256": bars_hash(bars),
        "csv": csv_path.name,
        "written_at_utc": dt.datetime.now(UTC).isoformat(),
    }
    if extra:
        manifest.update(extra)
    man_tmp = man_path.with_suffix(".json.tmp")
    man_tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    man_tmp.replace(man_path)
    return manifest


def read_cache(symbol: str, timeframe: str,
               out_dir: Path = config.BARS_DIR) -> List[Bar]:
    path = cache_csv_path(symbol, timeframe, out_dir)
    if not path.exists():
        raise FileNotFoundError(f"no cached bars for {symbol} {timeframe}: {path}")
    bars: List[Bar] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            bars.append(Bar(
                time=int(float(row["time"])),
                open=float(row["open"]), high=float(row["high"]),
                low=float(row["low"]), close=float(row["close"]),
                volume=float(row.get("volume") or 0.0),
            ))
    return bars


def read_manifest(symbol: str, timeframe: str,
                  out_dir: Path = config.BARS_DIR) -> Optional[Dict[str, Any]]:
    path = cache_manifest_path(symbol, timeframe, out_dir)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def load_all_manifests(out_dir: Path = config.BARS_DIR) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not Path(out_dir).exists():
        return out
    for p in sorted(Path(out_dir).glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            continue
    return out


# ---------------------------------------------------------------------------
# MT5 data source
# ---------------------------------------------------------------------------
class MT5DataSource:
    """Thin read-only adapter around the MetaTrader5 Python module."""

    def __init__(self, terminal_path: str = TERMINAL_PATH, mt5_module: Any = None):
        self.terminal_path = terminal_path
        self._mt5 = mt5_module
        self._initialized = False

    @property
    def mt5(self):
        if self._mt5 is None:
            import MetaTrader5 as mt5  # type: ignore
            self._mt5 = mt5
        return self._mt5

    def connect(self) -> bool:
        if self._initialized:
            return True
        mt5 = self.mt5
        kwargs = {}
        if self.terminal_path and Path(self.terminal_path).exists():
            kwargs["path"] = self.terminal_path
        ok = bool(mt5.initialize(**kwargs))
        self._initialized = ok
        return ok

    def shutdown(self) -> None:
        if self._initialized:
            try:
                self.mt5.shutdown()
            except Exception:
                pass
            self._initialized = False

    def latest_tick_time(self, symbol: str) -> float:
        mt5 = self.mt5
        tick = mt5.symbol_info_tick(symbol)
        if tick is not None and getattr(tick, "time", 0) > 0:
            return float(tick.time)
        return time.time()

    def get_tick(self, symbol: str) -> Optional[Dict[str, float]]:
        mt5 = self.mt5
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            mt5.symbol_select(symbol, True)
            tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return None
        return {"time": float(tick.time), "bid": float(tick.bid),
                "ask": float(tick.ask), "last": float(getattr(tick, "last", 0.0) or 0.0)}

    def get_symbol_info_raw(self, symbol: str) -> Any:
        mt5 = self.mt5
        info = mt5.symbol_info(symbol)
        if info is None:
            mt5.symbol_select(symbol, True)
            info = mt5.symbol_info(symbol)
        return info

    def get_spec(self, symbol: str) -> Optional[SymbolSpec]:
        info = self.get_symbol_info_raw(symbol)
        if info is None:
            return None
        data = {
            "point": info.point, "digits": info.digits,
            "trade_tick_size": getattr(info, "trade_tick_size", info.point),
            "trade_tick_value": getattr(info, "trade_tick_value", 0.0),
            "volume_min": info.volume_min, "volume_max": info.volume_max,
            "volume_step": info.volume_step,
            "trade_stops_level": getattr(info, "trade_stops_level", 0),
            "spread": getattr(info, "spread", 0),
            "swap_long": info.swap_long, "swap_short": info.swap_short,
            "swap_mode": info.swap_mode,
            "swap_rollover3days": getattr(info, "swap_rollover3days", 3),
        }
        return SymbolSpec.from_mt5_info(symbol, data)

    def get_closed_bars(self, symbol: str, timeframe: str,
                        max_bars: Optional[int] = None,
                        chunk_bars: Optional[int] = None,
                        ref_time: Optional[float] = None) -> List[Bar]:
        """Bounded chunked fetch of closed bars ending with the latest bar."""
        mt5 = self.mt5
        tf_const = getattr(mt5, TF_ATTR[timeframe])
        limit = max_bars or TIMEFRAME_MAX_BARS[timeframe]
        chunk = chunk_bars or TIMEFRAME_CHUNK_BARS[timeframe]
        chunk = min(chunk, limit)
        if ref_time is None:
            ref_time = self.latest_tick_time(symbol)
        collected: List[Bar] = []
        pos = 0
        while pos < limit:
            count = min(chunk, limit - pos)
            rates = mt5.copy_rates_from_pos(symbol, tf_const, pos, count)
            if rates is None or len(rates) == 0:
                break
            batch = [
                Bar(time=int(r["time"]), open=float(r["open"]), high=float(r["high"]),
                    low=float(r["low"]), close=float(r["close"]),
                    volume=float(r.get("tick_volume", 0) if hasattr(r, "get") else r["tick_volume"]))
                for r in rates
            ]
            collected.extend(batch)
            if len(rates) < count:
                break
            pos += count
        bars, _ = normalize_bars(collected)
        bars = drop_unclosed_bars(bars, timeframe_seconds(timeframe), ref_time)
        return bars


def fetch_and_cache(ds: MT5DataSource, symbol: str, timeframe: str,
                    out_dir: Path = config.BARS_DIR,
                    max_bars: Optional[int] = None) -> Dict[str, Any]:
    bars = ds.get_closed_bars(symbol, timeframe, max_bars=max_bars)
    spec = ds.get_spec(symbol)
    extra = {"source": "MT5", "symbol_spec": spec.to_dict() if spec else None}
    return write_cache(symbol, timeframe, bars, out_dir=out_dir, extra=extra)


# ---------------------------------------------------------------------------
# Symbol specs cache
# ---------------------------------------------------------------------------
def save_symbol_specs(specs: Dict[str, SymbolSpec],
                      path: Path = config.SYMBOL_SPECS_FILE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "saved_at_utc": dt.datetime.now(UTC).isoformat(),
        "specs": {s: sp.to_dict() for s, sp in sorted(specs.items())},
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_symbol_specs(path: Path = config.SYMBOL_SPECS_FILE,
                      symbols: Optional[Iterable[str]] = None) -> Dict[str, SymbolSpec]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"symbol spec cache not found: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    wanted = set(symbols) if symbols is not None else None
    out: Dict[str, SymbolSpec] = {}
    for sym, d in payload["specs"].items():
        if wanted is not None and sym not in wanted:
            continue
        out[sym] = SymbolSpec(**d)
    return out


def required_history_years(strategy: str) -> float:
    return 10.0 if strategy == config.S1 else 3.0


def coverage_report(out_dir: Path = config.BARS_DIR) -> List[Dict[str, Any]]:
    """Per strategy/symbol/timeframe coverage vs required years (for Phase 3)."""
    rows: List[Dict[str, Any]] = []
    for strategy, symbols in config.STRATEGY_SYMBOLS.items():
        tf = config.STRATEGY_TIMEFRAME[strategy]
        years_needed = required_history_years(strategy)
        for sym in symbols:
            man = read_manifest(sym, tf, out_dir)
            if not man or not man.get("count"):
                rows.append({"strategy": strategy, "symbol": sym, "timeframe": tf,
                             "count": 0, "start": None, "end": None,
                             "years": 0.0, "required_years": years_needed,
                             "shortfall": True})
                continue
            first = parse_iso_utc(man["first_bar_utc"])
            last = parse_iso_utc(man["last_bar_utc"])
            years = (last - first) / (365.25 * 86400)
            rows.append({"strategy": strategy, "symbol": sym, "timeframe": tf,
                         "count": man["count"], "start": man["first_bar_utc"],
                         "end": man["last_bar_utc"], "years": round(years, 2),
                         "required_years": years_needed,
                         "shortfall": bool(years + 0.05 < years_needed)})
    return rows
