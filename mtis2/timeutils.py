"""Time utilities: UTC / Europe-London conversion and swap day counting.

Deriv-MT5 bar timestamps were verified empirically to be UTC year-round
(summer Sunday open 21:00 UTC, winter 22:00 UTC; MQL5 TimeTradeServer ==
TimeGMT on 2026-12-30).  Strategy 2 session boundaries are defined in
Europe/London and therefore convert with ``zoneinfo`` so DST is handled.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from . import config

UTC = dt.timezone.utc
LONDON = ZoneInfo(config.LONDON_TZ_NAME)


def utc_dt(ts: int | float) -> dt.datetime:
    return dt.datetime.fromtimestamp(int(ts), UTC)


def to_london(ts: int | float) -> dt.datetime:
    return dt.datetime.fromtimestamp(int(ts), UTC).astimezone(LONDON)


def london_date(ts: int | float) -> dt.date:
    return to_london(ts).date()


def london_time(ts: int | float) -> dt.time:
    return to_london(ts).time()


def utc_day(ts: int | float) -> dt.date:
    return utc_dt(ts).date()


def bar_close_time(bar_time: int, timeframe: str) -> int:
    return int(bar_time) + config.TIMEFRAME_SECONDS[timeframe]


def swap_units(entry_ts: int, exit_ts: int, rollover3day: int = 3) -> int:
    """Number of swap charges for a position held from entry_ts to exit_ts.

    A charge occurs at each weekday rollover (Mon-Fri nights) crossed while the
    position is open, with the broker's triple-swap day weighted x3.  MT5
    ``swap_rollover3days`` uses 0=Sunday, 1=Monday, ..., 3=Wednesday, ...
    For derivative instruments whose triple-swap day is not set (None/<0), no
    weighting is applied.
    """
    if exit_ts <= entry_ts:
        return 0
    entry = utc_dt(entry_ts)
    exit_ = utc_dt(exit_ts)
    day = entry.date()
    last = exit_.date()
    units = 0
    while day <= last:
        # rollover at the end of `day` (midnight of day+1)
        nxt = dt.datetime(day.year, day.month, day.day, tzinfo=UTC) + dt.timedelta(days=1)
        if entry < nxt <= exit_:
            # convert MT5 day index (0=Sunday) to Python weekday (0=Monday)
            mt5_day = (day.weekday() + 1) % 7
            if mt5_day in (1, 2, 3, 4, 5):  # Monday..Friday nights carry swap
                weight = 3 if (rollover3day is not None and rollover3day >= 0
                               and mt5_day == int(rollover3day)) else 1
                units += weight
        day += dt.timedelta(days=1)
    return units


def date_range_utc(start_ts: int, end_ts: int) -> list[dt.date]:
    d = utc_dt(start_ts).date()
    last = utc_dt(end_ts).date()
    out = []
    while d <= last:
        out.append(d)
        d += dt.timedelta(days=1)
    return out
