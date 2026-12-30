import datetime as dt
import unittest

from mtis2.timeutils import (bar_close_time, london_date, swap_units, to_london,
                             utc_day, utc_dt)
from mtis2.tests.helpers import ts_utc


class TestLondonConversion(unittest.TestCase):
    def test_winter_is_gmt(self):
        lt = to_london(ts_utc(2026, 1, 15, 12, 0))
        self.assertEqual((lt.hour, lt.minute), (12, 0))
        self.assertEqual(lt.utcoffset(), dt.timedelta(0))

    def test_summer_is_bst(self):
        lt = to_london(ts_utc(2026, 7, 1, 12, 0))
        self.assertEqual((lt.hour, lt.minute), (13, 0))
        self.assertEqual(lt.utcoffset(), dt.timedelta(hours=1))

    def test_spring_forward_boundary(self):
        # 2026-03-29: clocks jump 01:00 GMT -> 02:00 BST
        before = to_london(ts_utc(2026, 3, 29, 0, 59))
        after = to_london(ts_utc(2026, 3, 29, 1, 0))
        self.assertEqual((before.hour, before.minute), (0, 59))
        self.assertEqual((after.hour, after.minute), (2, 0))

    def test_fall_back_boundary(self):
        # 2026-10-25: clocks go back 02:00 BST -> 01:00 GMT
        before = to_london(ts_utc(2026, 10, 25, 0, 59))
        after = to_london(ts_utc(2026, 10, 25, 1, 0))
        self.assertEqual((before.hour, before.minute), (1, 59))
        self.assertEqual((after.hour, after.minute), (1, 0))

    def test_london_date_can_differ_from_utc_date_in_summer(self):
        ts = ts_utc(2026, 7, 1, 23, 30)  # 00:30 BST on 2 July
        self.assertEqual(london_date(ts), dt.date(2026, 7, 2))
        self.assertEqual(utc_day(ts), dt.date(2026, 7, 1))

    def test_bar_close_time(self):
        t = ts_utc(2026, 7, 1, 12, 0)
        self.assertEqual(bar_close_time(t, "M15"), t + 900)
        self.assertEqual(bar_close_time(t, "H1"), t + 3600)
        self.assertEqual(bar_close_time(t, "D1"), t + 86400)

    def test_utc_dt(self):
        d = utc_dt(ts_utc(2026, 7, 1, 0, 0))
        self.assertEqual(d.tzinfo, dt.timezone.utc)


class TestSwapUnits(unittest.TestCase):
    def test_no_overnight_no_swap(self):
        a = ts_utc(2026, 1, 5, 10, 0)   # Monday
        b = ts_utc(2026, 1, 5, 22, 0)
        self.assertEqual(swap_units(a, b, 3), 0)
        self.assertEqual(swap_units(b, b, 3), 0)

    def test_single_weeknight(self):
        a = ts_utc(2026, 1, 5, 22, 0)   # Mon 22:00
        b = ts_utc(2026, 1, 6, 1, 0)    # Tue 01:00
        self.assertEqual(swap_units(a, b, 3), 1)

    def test_wednesday_triple_swap(self):
        a = ts_utc(2026, 1, 7, 22, 0)   # Wednesday
        b = ts_utc(2026, 1, 8, 1, 0)    # Thursday
        self.assertEqual(swap_units(a, b, 3), 3)

    def test_friday_night_single_weekend_zero(self):
        a = ts_utc(2026, 1, 9, 22, 0)   # Friday
        b = ts_utc(2026, 1, 10, 1, 0)   # Saturday
        self.assertEqual(swap_units(a, b, 3), 1)
        c = ts_utc(2026, 1, 10, 1, 0)
        d = ts_utc(2026, 1, 11, 1, 0)
        self.assertEqual(swap_units(c, d, 3), 0)

    def test_monday_to_thursday_multi_night(self):
        a = ts_utc(2026, 1, 5, 22, 0)   # Mon
        b = ts_utc(2026, 1, 8, 2, 0)    # Thu
        # Mon, Tue nights = 1 each, Wed = 3 -> 5
        self.assertEqual(swap_units(a, b, 3), 5)

    def test_friday_to_monday(self):
        a = ts_utc(2026, 1, 9, 22, 0)   # Fri
        b = ts_utc(2026, 1, 12, 1, 0)   # Mon
        self.assertEqual(swap_units(a, b, 3), 1)

    def test_no_triple_when_rollover_disabled(self):
        a = ts_utc(2026, 1, 7, 22, 0)
        b = ts_utc(2026, 1, 8, 1, 0)
        self.assertEqual(swap_units(a, b, -1), 1)


if __name__ == "__main__":
    unittest.main()
