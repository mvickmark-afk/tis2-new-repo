"""MT5 / MQL5 economic calendar access for MTIS2 news filtering.

Background (why this module fetches from MQL5.com):
  The installed MetaTrader5 Python module has no calendar API, and the terminal's
  MQL5 ``CalendarCountries``/``CalendarValueHistory`` calls returned error 5401
  (no calendar database) while the local MCP endpoint rejected authentication.
  The MT5 terminal's own Calendar tab is powered by the MQL5.com economic
  calendar; this module downloads the exact same MQL5 economic calendar via the
  endpoint used by the MQL5.com Calendar page (``/en/economic-calendar/content``)
  and caches high-impact events locally for historical and live filtering.

The cache stores high-importance events for the eight FX currencies used by
MTIS2, in UTC.  ``EconomicCalendar.news_status`` is fail-closed: if the cache is
missing or does not cover the queried time, intraday signals are blocked.
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import config
from .symbols import symbol_currencies

CALENDAR_URL = "https://www.mql5.com/en/economic-calendar/content"
CALENDAR_PAGE = "https://www.mql5.com/en/economic-calendar"
ALL_CURRENCIES_MASK = 262143
HIGH_IMPORTANCE_MASK = 8
DEFAULT_EVENTS_FILE = config.CALENDAR_DIR / "high_impact_events.jsonl"
DEFAULT_MANIFEST_FILE = config.CALENDAR_DIR / "manifest.json"


@dataclass(frozen=True)
class CalendarEvent:
    ts: int              # UTC epoch seconds of the release
    currency: str
    name: str
    event_id: int = 0
    importance: str = "high"

    def iso(self) -> str:
        return dt.datetime.fromtimestamp(self.ts, dt.timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Parsing / fetching
# ---------------------------------------------------------------------------
def parse_calendar_payload(payload: object,
                           currencies: Sequence[str] = config.NEWS_CURRENCIES
                           ) -> List[CalendarEvent]:
    """Parse the MQL5 calendar JSON payload into high-impact CalendarEvents."""
    if not isinstance(payload, list):
        return []
    wanted = {c.upper() for c in currencies}
    events: List[CalendarEvent] = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        if str(row.get("Importance", "")).lower() != "high":
            continue
        ccy = str(row.get("CurrencyCode") or "").upper()
        if ccy not in wanted:
            continue
        release_ms = row.get("ReleaseDate")
        ts: Optional[int] = None
        if isinstance(release_ms, (int, float)):
            ts = int(release_ms // 1000)
        elif isinstance(row.get("FullDate"), str):
            try:
                d = dt.datetime.fromisoformat(row["FullDate"].replace("Z", "+00:00"))
                if d.tzinfo is None:
                    d = d.replace(tzinfo=dt.timezone.utc)
                ts = int(d.timestamp())
            except ValueError:
                ts = None
        if ts is None:
            continue
        name = " ".join(str(row.get("EventName") or "").split())
        events.append(CalendarEvent(
            ts=ts, currency=ccy, name=name,
            event_id=int(row.get("Id") or 0), importance="high",
        ))
    return events


def _month_windows(start: dt.date, end: dt.date) -> List[Tuple[dt.datetime, dt.datetime]]:
    """Calendar-month windows covering [start, end] (UTC).

    The MQL5 calendar endpoint returns an empty list for wider historical
    ranges (verified: a 3-month 2024 window returned [], while every monthly
    window returned ~70-90 high-impact events), so the fetcher uses one request
    per calendar month.
    """
    windows: List[Tuple[dt.datetime, dt.datetime]] = []
    start_dt = dt.datetime(start.year, start.month, start.day, tzinfo=dt.timezone.utc)
    end_excl = dt.datetime(end.year, end.month, end.day, tzinfo=dt.timezone.utc) + dt.timedelta(days=1)
    month = dt.datetime(start.year, start.month, 1, tzinfo=dt.timezone.utc)
    while month < end_excl:
        if month.month == 12:
            nxt = dt.datetime(month.year + 1, 1, 1, tzinfo=dt.timezone.utc)
        else:
            nxt = dt.datetime(month.year, month.month + 1, 1, tzinfo=dt.timezone.utc)
        w_from = max(month, start_dt)
        w_to = min(nxt, end_excl)
        windows.append((w_from, w_to))
        month = nxt
    return windows


def fetch_calendar(start: dt.date = config.CALENDAR_START,
                   end: dt.date = config.CALENDAR_END,
                   out_file: Path = DEFAULT_EVENTS_FILE,
                   manifest_file: Path = DEFAULT_MANIFEST_FILE,
                   raw_dir: Optional[Path] = None,
                   sleep_seconds: float = 1.5,
                   max_retries: int = 5,
                   verbose: bool = True) -> Dict:
    """Download high-impact MQL5 calendar events and write a local cache.

    Returns the manifest dictionary.  Raises RuntimeError if a window fails
    after retries so a partial calendar cannot silently look complete.
    """
    out_file = Path(out_file)
    manifest_file = Path(manifest_file)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    if raw_dir is None:
        raw_dir = out_file.parent / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def get_page() -> None:
        req = urllib.request.Request(CALENDAR_PAGE, headers={"User-Agent": ua})
        try:
            opener.open(req, timeout=30).read()
        except Exception:
            pass  # cookies are a nicety; POST carries everything needed

    def post_window(from_dt: dt.datetime, to_dt: dt.datetime) -> List[dict]:
        data = {
            "date_mode": "0",
            "from": from_dt.strftime("%Y-%m-%dT%H:%M:%S"),
            "to": to_dt.strftime("%Y-%m-%dT%H:%M:%S"),
            "importance": str(HIGH_IMPORTANCE_MASK),
            "currencies": str(ALL_CURRENCIES_MASK),
        }
        body = urllib.parse.urlencode(data).encode()
        last_err: Optional[Exception] = None
        for attempt in range(max_retries):
            try:
                req = urllib.request.Request(CALENDAR_URL, data=body, headers={
                    "User-Agent": ua,
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": CALENDAR_PAGE,
                    "Accept": "application/json, text/javascript, */*; q=0.01",
                })
                resp = opener.open(req, timeout=60)
                text = resp.read().decode("utf-8", errors="replace")
                payload = json.loads(text)
                if not isinstance(payload, list):
                    raise ValueError("unexpected calendar payload")
                return payload
            except Exception as exc:  # network / JSON / HTTP
                last_err = exc
                if verbose:
                    print(f"  retry {attempt + 1}/{max_retries} "
                          f"{from_dt.date()}..{to_dt.date()}: {type(exc).__name__}: {exc}",
                          flush=True)
                time.sleep(min(2 ** attempt, 20))
                if attempt >= 2:
                    get_page()
        raise RuntimeError(f"calendar window {from_dt}..{to_dt} failed: {last_err}")

    get_page()
    windows = _month_windows(start, end)
    merged: Dict[Tuple[int, str, str, int], CalendarEvent] = {}
    raw_events = 0
    kept_raw_high_fx = 0
    windows_meta = []
    for idx, (w_from, w_to) in enumerate(windows, 1):
        to_inclusive = w_to - dt.timedelta(seconds=1)
        payload = post_window(w_from, to_inclusive)
        raw_events += len(payload)
        raw_path = raw_dir / f"{w_from.strftime('%Y-%m-%d')}_{w_to.strftime('%Y-%m-%d')}.json"
        raw_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        evs = parse_calendar_payload(payload, config.NEWS_CURRENCIES)
        kept_raw_high_fx += len(evs)
        for ev in evs:
            key = (ev.ts, ev.currency, ev.name, ev.event_id)
            merged[key] = ev
        windows_meta.append({
            "from": w_from.isoformat(), "to": w_to.isoformat(),
            "raw_rows": len(payload), "high_fx_rows": len(evs),
        })
        if verbose:
            print(f"[{idx}/{len(windows)}] {w_from.date()}..{w_to.date()} "
                  f"rows={len(payload)} high_fx={len(evs)} total={len(merged)}", flush=True)
        if idx < len(windows):
            time.sleep(sleep_seconds)

    events = sorted(merged.values(), key=lambda e: (e.ts, e.currency, e.name))
    tmp = out_file.with_suffix(out_file.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        for ev in events:
            fh.write(json.dumps({
                "ts": ev.ts, "time_utc": ev.iso(), "currency": ev.currency,
                "name": ev.name, "event_id": ev.event_id,
                "importance": ev.importance,
            }, ensure_ascii=False) + "\n")
    tmp.replace(out_file)
    digest = hashlib.sha256(out_file.read_bytes()).hexdigest()

    by_year: Dict[str, int] = {}
    by_currency: Dict[str, int] = {}
    for ev in events:
        y = dt.datetime.fromtimestamp(ev.ts, dt.timezone.utc).strftime("%Y")
        by_year[y] = by_year.get(y, 0) + 1
        by_currency[ev.currency] = by_currency.get(ev.currency, 0) + 1
    start_ts = int(dt.datetime(start.year, start.month, start.day, tzinfo=dt.timezone.utc).timestamp())
    end_ts = int((dt.datetime(end.year, end.month, end.day, tzinfo=dt.timezone.utc)
                  + dt.timedelta(days=1)).timestamp())
    manifest = {
        "source": "MQL5.com economic calendar (MT5 calendar data feed)",
        "source_url": CALENDAR_URL,
        "fetched_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "requested_start": start.isoformat(),
        "requested_end": end.isoformat(),
        "coverage_start_ts": start_ts,
        "coverage_end_ts": end_ts,
        "events_file": out_file.name,
        "events_count": len(events),
        "raw_rows": raw_events,
        "high_fx_rows_before_dedupe": kept_raw_high_fx,
        "by_year": dict(sorted(by_year.items())),
        "by_currency": dict(sorted(by_currency.items())),
        "windows": windows_meta,
        "sha256": digest,
    }
    manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


# ---------------------------------------------------------------------------
# Runtime calendar / news filter
# ---------------------------------------------------------------------------
class EconomicCalendar:
    """In-memory, per-currency indexed high-impact economic calendar."""

    def __init__(self, events_file: Optional[Path] = None,
                 manifest_file: Optional[Path] = None,
                 events: Optional[Iterable[CalendarEvent]] = None,
                 coverage: Optional[Tuple[int, int]] = None):
        self.events_file = Path(events_file) if events_file else DEFAULT_EVENTS_FILE
        self.manifest_file = Path(manifest_file) if manifest_file else DEFAULT_MANIFEST_FILE
        self._by_ccy: Dict[str, Tuple[List[int], List[CalendarEvent]]] = {}
        self.coverage: Optional[Tuple[int, int]] = None
        if events is not None:
            self._set_events(list(events), coverage)
        else:
            self.load()

    def load(self) -> "EconomicCalendar":
        events: List[CalendarEvent] = []
        if self.events_file.exists():
            for line in self.events_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                events.append(CalendarEvent(
                    ts=int(row["ts"]),
                    currency=str(row["currency"]).upper(),
                    name=str(row.get("name", "")),
                    event_id=int(row.get("event_id") or 0),
                    importance=str(row.get("importance", "high")),
                ))
        coverage = None
        if self.manifest_file.exists():
            try:
                man = json.loads(self.manifest_file.read_text(encoding="utf-8"))
                coverage = (int(man["coverage_start_ts"]), int(man["coverage_end_ts"]))
            except Exception:
                coverage = None
        self._set_events(events, coverage)
        return self

    def _set_events(self, events: List[CalendarEvent],
                    coverage: Optional[Tuple[int, int]]) -> None:
        grouped: Dict[str, List[CalendarEvent]] = {}
        for ev in events:
            grouped.setdefault(ev.currency.upper(), []).append(ev)
        self._by_ccy = {}
        for ccy, evs in grouped.items():
            evs.sort(key=lambda e: (e.ts, e.name, e.event_id))
            self._by_ccy[ccy] = ([e.ts for e in evs], evs)
        if coverage is not None:
            self.coverage = coverage
        elif events:
            all_ts = [e.ts for e in events]
            self.coverage = (min(all_ts), max(all_ts))
        else:
            self.coverage = None

    def covers(self, ts: int) -> bool:
        if self.coverage is None:
            return False
        return self.coverage[0] <= int(ts) <= self.coverage[1]

    def events_between(self, start_ts: int, end_ts: int,
                       currencies: Optional[Sequence[str]] = None,
                       window_minutes: Optional[float] = None) -> List[CalendarEvent]:
        """Events in [start_ts, end_ts] (optionally +/- window_minutes)."""
        lo, hi = start_ts, end_ts
        if window_minutes is not None:
            w = int(round(window_minutes * 60))
            lo -= w
            hi += w
        ccys = [c.upper() for c in currencies] if currencies else sorted(self._by_ccy)
        out: List[CalendarEvent] = []
        for ccy in ccys:
            entry = self._by_ccy.get(ccy)
            if not entry:
                continue
            times, evs = entry
            i = bisect.bisect_left(times, lo)
            while i < len(times) and times[i] <= hi:
                out.append(evs[i])
                i += 1
        out.sort(key=lambda e: (e.ts, e.currency, e.name))
        return out

    def news_status(self, ts: int, currencies: Sequence[str],
                    window_minutes: float = config.NEWS_WINDOW_MINUTES
                    ) -> Tuple[str, Optional[CalendarEvent]]:
        """Return (status, blocking_event).

        status is "clear", "news_block" or "calendar_unavailable".
        Fail-closed: queried time outside calendar coverage is unavailable.
        Window is inclusive: abs(event.ts - ts) <= window_minutes * 60.
        """
        if not self.covers(ts):
            return "calendar_unavailable", None
        w = int(round(window_minutes * 60))
        hits = self.events_between(ts - w, ts + w, currencies=currencies)
        if hits:
            # nearest event first, deterministic tie-break by currency/name
            hits.sort(key=lambda e: (abs(e.ts - ts), e.ts, e.currency, e.name))
            return "news_block", hits[0]
        return "clear", None


class NewsFilter:
    """News filter for intraday strategies (S2, S3)."""

    INTRADAY_STRATEGIES = (config.S2, config.S3)

    def __init__(self, calendar: EconomicCalendar,
                 window_minutes: float = config.NEWS_WINDOW_MINUTES):
        self.calendar = calendar
        self.window_minutes = window_minutes

    def check(self, strategy: str, symbol: str, signal_close_ts: int
              ) -> Tuple[bool, str, str]:
        """Return (allowed, journal_status, reason).

        Daily strategy S1 is not subject to the intraday news filter; it returns
        status "not_applicable".  For S2/S3 the check is performed at the signal
        bar close time (the decision/entry moment) for the two currencies of the
        symbol.  If the calendar does not cover the timestamp the signal is
        blocked (fail-closed) with status "calendar_unavailable".
        """
        if strategy not in self.INTRADAY_STRATEGIES:
            return True, "not_applicable", ""
        try:
            currencies = symbol_currencies(symbol)
        except ValueError as exc:
            return False, "calendar_unavailable", f"symbol currencies: {exc}"
        status, event = self.calendar.news_status(
            int(signal_close_ts), currencies, self.window_minutes)
        if status == "calendar_unavailable":
            return False, "calendar_unavailable", "economic calendar does not cover this time"
        if status == "news_block" and event is not None:
            t = dt.datetime.fromtimestamp(event.ts, dt.timezone.utc)
            return False, f"news_block", (
                f"{event.currency} {event.name} at {t.strftime('%Y-%m-%d %H:%M')} UTC "
                f"within +/-{self.window_minutes:g} min")
        return True, "clear", ""


def news_block_reason(calendar: EconomicCalendar, strategy: str, symbol: str,
                      signal_close_ts: int,
                      window_minutes: float = config.NEWS_WINDOW_MINUTES
                      ) -> Optional[str]:
    allowed, _status, reason = NewsFilter(calendar, window_minutes).check(
        strategy, symbol, signal_close_ts)
    return None if allowed else reason


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="MTIS2 MQL5 calendar fetcher")
    parser.add_argument("--fetch", action="store_true",
                        help="download calendar cache from MQL5.com")
    parser.add_argument("--start", default=config.CALENDAR_START.isoformat())
    parser.add_argument("--end", default=config.CALENDAR_END.isoformat())
    parser.add_argument("--sleep", type=float, default=1.5)
    args = parser.parse_args(argv)
    if args.fetch:
        start = dt.date.fromisoformat(args.start)
        end = dt.date.fromisoformat(args.end)
        man = fetch_calendar(start=start, end=end, sleep_seconds=args.sleep)
        print(json.dumps({k: man[k] for k in (
            "events_count", "raw_rows", "by_year", "by_currency",
            "coverage_start_ts", "coverage_end_ts", "sha256")}, indent=2))
        return 0
    cal = EconomicCalendar()
    print("events:", sum(len(v[1]) for v in cal._by_ccy.values()),
          "coverage:", cal.coverage)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
