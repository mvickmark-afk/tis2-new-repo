import datetime as dt
import json
import unittest
from unittest import mock

from mtis2 import config
from mtis2.calendar import (CalendarEvent, EconomicCalendar, NewsFilter,
                            fetch_calendar, parse_calendar_payload)
from mtis2.tests.helpers import make_tmpdir, ts_utc


class TestCalendarEventAndParsing(unittest.TestCase):
    def test_calendar_event_iso(self):
        ev = CalendarEvent(ts=ts_utc(2025, 1, 6, 8, 30), currency="USD",
                           name="NFP", event_id=1)
        self.assertTrue(ev.iso().startswith("2025-01-06T08:30"))

    def test_parse_filters_high_impact_and_wanted_currencies(self):
        payload = [
            {"Importance": "high", "CurrencyCode": "USD",
             "EventName": "NFP", "ReleaseDate": ts_utc(2025, 1, 3, 13, 30) * 1000,
             "FullDate": "2025-01-03T13:30:00Z", "Id": 7},
            {"Importance": "low", "CurrencyCode": "USD",
             "EventName": "low", "ReleaseDate": ts_utc(2025, 1, 3, 14, 0) * 1000,
             "FullDate": "2025-01-03T14:00:00Z", "Id": 8},
            {"Importance": "high", "CurrencyCode": "JPY",
             "EventName": "BOJ", "ReleaseDate": ts_utc(2025, 1, 3, 1, 0) * 1000,
             "FullDate": "2025-01-03T01:00:00Z", "Id": 9},
            {"Importance": "HIGH", "CurrencyCode": "usd",
             "EventName": "CPI", "ReleaseDate": ts_utc(2025, 1, 3, 13, 30) * 1000,
             "FullDate": "2025-01-03T13:30:00Z", "Id": 10},
        ]
        evs = parse_calendar_payload(payload, ["USD"])
        self.assertEqual(len(evs), 2)
        self.assertEqual({e.currency for e in evs}, {"USD"})
        self.assertEqual({e.name for e in evs}, {"NFP", "CPI"})
        self.assertEqual(evs[0].event_id, 7)
        self.assertEqual(evs[1].event_id, 10)

    def test_parse_skips_non_list_and_missing_release_date(self):
        self.assertEqual(parse_calendar_payload({"not": "a list"}), [])
        self.assertEqual(parse_calendar_payload([
            {"Importance": "high", "CurrencyCode": "USD", "EventName": "x"}]), [])
        self.assertEqual(parse_calendar_payload("not json"), [])

    def test_parse_from_iso_full_date(self):
        payload = [{"Importance": "high", "CurrencyCode": "EUR",
                    "EventName": "CPI", "ReleaseDate": None,
                    "FullDate": "2025-01-10T10:00:00+01:00", "Id": 2}]
        evs = parse_calendar_payload(payload, ["EUR"])
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].currency, "EUR")


class TestEconomicCalendar(unittest.TestCase):
    def setUp(self):
        self.events = [
            (ts_utc(2025, 1, 6, 8, 30), "USD", "NFP"),
            (ts_utc(2025, 1, 6, 14, 0), "EUR", "ECB"),
            (ts_utc(2025, 1, 7, 8, 30), "USD", "CPI"),
        ]
        self.cal = EconomicCalendar(events=[], coverage=None)
        self.cal._set_events(
            [CalendarEvent(ts=t, currency=c, name=n, event_id=i)
             for i, (t, c, n) in enumerate(self.events)],
            (ts_utc(2025, 1, 1), ts_utc(2025, 1, 31)))

    def test_covers(self):
        self.assertTrue(self.cal.covers(ts_utc(2025, 1, 6, 12, 0)))
        self.assertFalse(self.cal.covers(ts_utc(2024, 12, 31)))
        self.assertFalse(EconomicCalendar(events=[], coverage=None).covers(123))

    def test_news_status_clear_and_block(self):
        ts = ts_utc(2025, 1, 6, 9, 0)  # within +30 min of USD NFP at 8:30
        status, ev = self.cal.news_status(ts, ["USD", "EUR"])
        self.assertEqual(status, "news_block")
        self.assertIsNotNone(ev)
        self.assertEqual(ev.name, "NFP")

        ts2 = ts_utc(2025, 1, 6, 10, 0)  # 90 min after NFP, before ECB at 14:00
        status2, _ = self.cal.news_status(ts2, ["USD", "EUR"])
        self.assertEqual(status2, "clear")

    def test_news_status_fail_closed_outside_coverage(self):
        status, ev = self.cal.news_status(ts_utc(2024, 6, 1), ["USD"])
        self.assertEqual(status, "calendar_unavailable")
        self.assertIsNone(ev)

    def test_news_status_inclusive_window(self):
        ts = ts_utc(2025, 1, 6, 8, 0)  # exactly 30 min before NFP -> blocked
        status, ev = self.cal.news_status(ts, ["USD"], window_minutes=30)
        self.assertEqual(status, "news_block")
        ts = ts_utc(2025, 1, 6, 7, 59)  # 31 min before -> clear
        status2, _ = self.cal.news_status(ts, ["USD"], window_minutes=30)
        self.assertEqual(status2, "clear")

    def test_events_between_window(self):
        hits = self.cal.events_between(ts_utc(2025, 1, 6, 8, 0),
                                       ts_utc(2025, 1, 6, 9, 0), window_minutes=60)
        names = {h.name for h in hits}
        self.assertEqual(names, {"NFP"})

    def test_load_uses_cache_files(self):
        tmp = make_tmpdir()
        ev_file = tmp / "events.jsonl"
        man_file = tmp / "manifest.json"
        evs = [CalendarEvent(ts=ts_utc(2025, 1, 6), currency="USD", name="X")]
        ev_file.write_text("".join(
            json.dumps({"ts": e.ts, "currency": e.currency, "name": e.name,
                        "event_id": e.event_id, "importance": "high"}) + "\n"
            for e in evs))
        man = {"coverage_start_ts": ts_utc(2025, 1, 1),
               "coverage_end_ts": ts_utc(2025, 2, 1)}
        man_file.write_text(json.dumps(man))
        cal = EconomicCalendar(events_file=ev_file, manifest_file=man_file)
        self.assertTrue(cal.covers(ts_utc(2025, 1, 6)))
        self.assertFalse(cal.covers(ts_utc(2024, 12, 1)))


class TestNewsFilter(unittest.TestCase):
    def setUp(self):
        self.events = [
            (ts_utc(2025, 1, 6, 8, 30), "USD", "NFP"),
            (ts_utc(2025, 1, 6, 14, 0), "GBP", "BOE"),
        ]
        self.cal = EconomicCalendar(events=[],
                                    coverage=(ts_utc(2025, 1, 1), ts_utc(2025, 1, 31)))
        self.cal._set_events(
            [CalendarEvent(ts=t, currency=c, name=n, event_id=i)
             for i, (t, c, n) in enumerate(self.events)],
            self.cal.coverage)
        self.f = NewsFilter(self.cal)

    def test_s1_not_applicable(self):
        allowed, status, reason = self.f.check(config.S1, "EURUSD", ts_utc(2025, 1, 6))
        self.assertTrue(allowed)
        self.assertEqual(status, "not_applicable")

    def test_s2_s3_blocked_at_signal_close_for_pair_currencies(self):
        ts = ts_utc(2025, 1, 6, 8, 30)
        allowed, status, reason = self.f.check(config.S2, "EURUSD", ts)
        self.assertFalse(allowed)
        self.assertEqual(status, "news_block")
        self.assertIn("NFP", reason)

        allowed2, status2, _ = self.f.check(config.S3, "GBPUSD", ts_utc(2025, 1, 6, 14, 0))
        self.assertFalse(allowed2)

    def test_clear_for_pair_without_nearby_event(self):
        # USDJPY at 10:00: USD NFP was at 8:30 (90 min ago), GBP BOE at 14:00;
        # neither USD nor JPY has an event within +/-30 min -> clear.
        allowed, status, _ = self.f.check(config.S2, "USDJPY", ts_utc(2025, 1, 6, 10, 0))
        self.assertTrue(allowed)
        self.assertEqual(status, "clear")

    def test_usd_pair_blocked_by_usd_news(self):
        # USDJPY at 8:30 coincides with USD NFP -> blocked (USD leg).
        allowed, status, _ = self.f.check(config.S2, "USDJPY", ts_utc(2025, 1, 6, 8, 30))
        self.assertFalse(allowed)
        self.assertEqual(status, "news_block")


class TestMonthlyWindows(unittest.TestCase):
    def test_monthly_windows_cover_full_range_without_gaps(self):
        from mtis2.calendar import _month_windows
        start = dt.date(2019, 1, 1)
        end = dt.date(2020, 3, 15)
        windows = _month_windows(start, end)
        self.assertGreater(len(windows), 1)
        # windows are contiguous and ordered
        for i in range(1, len(windows)):
            self.assertEqual(windows[i - 1][1], windows[i][0])
        self.assertEqual(windows[0][0], dt.datetime(2019, 1, 1, tzinfo=dt.timezone.utc))
        self.assertEqual(windows[-1][1],
                         dt.datetime(2020, 3, 16, tzinfo=dt.timezone.utc))
        # each window is one calendar month (except possibly first/last partial)
        for w_from, w_to in windows:
            self.assertEqual(w_from.day, 1)
            self.assertLessEqual(w_from, w_to)


class TestFetcherRetryBehavior(unittest.TestCase):
    """fetch_calendar must raise RuntimeError when a window fails after retries
    (never silently return a partial calendar)."""
    def test_failing_window_raises(self):
        tmp = make_tmpdir()

        def boom_open(req, timeout=60):
            raise ConnectionError("boom")

        import mtis2.calendar as cal_mod
        with mock.patch.object(cal_mod.urllib.request, "build_opener",
                               return_value=mock.Mock(open=boom_open)):
            with self.assertRaises(RuntimeError):
                fetch_calendar(start=dt.date(2026, 12, 1), end=dt.date(2026, 12, 31),
                               out_file=tmp / "ev.jsonl",
                               manifest_file=tmp / "man.json",
                               sleep_seconds=0.0, max_retries=1, verbose=False)


if __name__ == "__main__":
    unittest.main()
