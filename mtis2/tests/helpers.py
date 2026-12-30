"""Shared test fixtures/helpers for MTIS2 unit tests."""
from __future__ import annotations

import datetime as dt
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from .. import config
from ..calendar import CalendarEvent, EconomicCalendar
from ..models import Bar
from ..risk import SymbolSpec

UTC = dt.timezone.utc
LONDON = ZoneInfo("Europe/London")


def ts_utc(y: int, m: int, d: int, hh: int = 0, mm: int = 0, ss: int = 0) -> int:
    return int(dt.datetime(y, m, d, hh, mm, ss, tzinfo=UTC).timestamp())


def ts_london(y: int, m: int, d: int, hh: int, mm: int = 0) -> int:
    return int(dt.datetime(y, m, d, hh, mm, tzinfo=LONDON).astimezone(UTC).timestamp())


def eurusd_spec(**overrides) -> SymbolSpec:
    params = dict(
        symbol="EURUSD", point=0.00001, digits=5, tick_size=0.00001,
        tick_value=1.0, volume_min=0.01, volume_max=100.0, volume_step=0.01,
        stops_level=0, spread_points=10.0, swap_long=-11.44, swap_short=-2.64,
        swap_mode=1, swap_rollover3days=3,
    )
    params.update(overrides)
    return SymbolSpec(**params)


def make_tmpdir(prefix: str = "mtis2_test_") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


def make_calendar(events: Sequence[Tuple[int, str, str]] = (),
                  coverage: Optional[Tuple[int, int]] = None
                  ) -> EconomicCalendar:
    evs = [CalendarEvent(ts=ts, currency=ccy, name=name, event_id=i + 1)
           for i, (ts, ccy, name) in enumerate(events)]
    return EconomicCalendar(events=evs, coverage=coverage)


def flat_bars(start_ts: int, tf_sec: int, count: int, base: float,
              half_range: float, volume: float = 100.0) -> List[Bar]:
    return [Bar(start_ts + i * tf_sec, base, base + half_range,
                base - half_range, base, volume) for i in range(count)]


def copy_live_journal(tmpdir: Path) -> Path:
    dst = tmpdir / "mtis_journal_copy.db"
    shutil.copy2(config.JOURNAL_DB, dst)
    return dst
