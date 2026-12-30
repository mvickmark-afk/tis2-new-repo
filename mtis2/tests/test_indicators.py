import unittest

from mtis2.indicators import (bollinger, percentile, sma, true_range, wilder_adx,
                              wilder_atr, wilder_rma)


class TestMovingAverages(unittest.TestCase):
    def test_sma_basic(self):
        self.assertEqual(sma([1, 2, 3, 4, 5], 3), [None, None, 2.0, 3.0, 4.0])
        self.assertEqual(sma([1, 2], 5), [None, None])
        with self.assertRaises(ValueError):
            sma([1, 2], 0)

    def test_wilder_rma_seed_and_recursion(self):
        vals = [1.0, 2.0, 3.0, 4.0, 5.0]
        out = wilder_rma(vals, 3)
        self.assertIsNone(out[1])
        self.assertAlmostEqual(out[2], 2.0)
        self.assertAlmostEqual(out[3], (2.0 * 2 + 4.0) / 3)
        self.assertAlmostEqual(out[4], (out[3] * 2 + 5.0) / 3)
        with self.assertRaises(ValueError):
            wilder_rma([None, 1.0, 2.0], 2)


class TestATR(unittest.TestCase):
    def test_true_range(self):
        tr = true_range([10, 12, 11], [8, 10, 9], [9, 11, 10])
        # bar0: 10-8=2; bar1: max(2, |12-9|=3, |10-9|=1)=3; bar2: max(2, 0, 1)=2
        self.assertEqual(tr, [2.0, 3.0, 2.0])

    def test_atr_constant_range(self):
        highs = [101.0] * 30
        lows = [99.0] * 30
        closes = [100.0] * 30
        atr = wilder_atr(highs, lows, closes, 14)
        self.assertIsNone(atr[12])
        self.assertAlmostEqual(atr[13], 2.0)
        for v in atr[13:]:
            self.assertAlmostEqual(v, 2.0)

    def test_atr_alignment_and_seed_mean(self):
        # bars: first TRs known; seed at index period-1 must be mean of first TRs
        highs = [10, 11, 12, 13, 14, 15]
        lows = [9, 10, 11, 12, 13, 14]
        closes = [9.5, 10.5, 11.5, 12.5, 13.5, 14.5]
        # TRs: bar0=1.0; bar1=max(1,1.5,0.5)=1.5; bar2=1.5; bar3=1.5
        atr = wilder_atr(highs, lows, closes, 3)
        self.assertIsNone(atr[1])
        self.assertAlmostEqual(atr[2], (1.0 + 1.5 + 1.5) / 3)
        self.assertAlmostEqual(atr[3], (atr[2] * 2 + 1.5) / 3)


class TestADX(unittest.TestCase):
    def test_alignment_and_uptrend(self):
        n = 60
        highs = [100.0 + i * 1.0 + 0.5 for i in range(n)]
        lows = [100.0 + i * 1.0 - 0.5 for i in range(n)]
        closes = [100.0 + i * 1.0 for i in range(n)]
        p = 14
        adx, pdi, mdi = wilder_adx(highs, lows, closes, p)
        self.assertIsNone(pdi[p - 1])
        self.assertIsNotNone(pdi[p])
        self.assertIsNone(adx[2 * p - 2])
        self.assertIsNotNone(adx[2 * p - 1])
        self.assertGreater(pdi[-1], mdi[-1])
        self.assertGreater(adx[-1], 25.0)
        self.assertTrue(0.0 <= adx[-1] <= 100.0)

    def test_downtrend_minus_di_dominant(self):
        n = 60
        highs = [200.0 - i * 1.0 + 0.5 for i in range(n)]
        lows = [200.0 - i * 1.0 - 0.5 for i in range(n)]
        closes = [200.0 - i * 1.0 for i in range(n)]
        adx, pdi, mdi = wilder_adx(highs, lows, closes, 14)
        self.assertGreater(mdi[-1], pdi[-1])
        self.assertGreater(adx[-1], 25.0)

    def test_flat_market_low_adx(self):
        n = 60
        highs = [100.5] * n
        lows = [99.5] * n
        closes = [100.0] * n
        adx, pdi, mdi = wilder_adx(highs, lows, closes, 14)
        self.assertIsNotNone(adx[-1])
        self.assertLess(adx[-1], 1.0)


class TestBollinger(unittest.TestCase):
    def test_constant_series_zero_width(self):
        mid, up, lo = bollinger([10.0] * 25, 20, 2.0)
        self.assertIsNone(mid[18])
        self.assertAlmostEqual(mid[19], 10.0)
        self.assertAlmostEqual(up[19], 10.0)
        self.assertAlmostEqual(lo[19], 10.0)

    def test_population_std(self):
        closes = [1.0, 2.0, 3.0, 4.0, 5.0]
        mid, up, lo = bollinger(closes, 5, 2.0)
        mean = 3.0
        std = (2.0) ** 0.5  # population std of 1..5
        self.assertAlmostEqual(mid[4], mean)
        self.assertAlmostEqual(up[4], mean + 2 * std)
        self.assertAlmostEqual(lo[4], mean - 2 * std)

    def test_invalid_period(self):
        with self.assertRaises(ValueError):
            bollinger([1.0, 2.0], 0)


class TestPercentile(unittest.TestCase):
    def test_linear_interpolation(self):
        self.assertAlmostEqual(percentile([1, 2, 3, 4], 80), 3.4)
        self.assertAlmostEqual(percentile([4, 1, 3, 2], 50), 2.5)
        self.assertAlmostEqual(percentile([5], 80), 5.0)
        self.assertAlmostEqual(percentile([1, 2, 3], 0), 1.0)
        self.assertAlmostEqual(percentile([1, 2, 3], 100), 3.0)
        self.assertIsNone(percentile([], 80))


if __name__ == "__main__":
    unittest.main()
