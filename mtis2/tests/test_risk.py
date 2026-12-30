import unittest

from mtis2 import config
from mtis2.models import Signal
from mtis2.risk import (AccountState, PositionSnapshot, RiskGate, SymbolSpec,
                        fixed_spread_price, position_open_risk, slippage_for_spread,
                        swap_cost)
from mtis2.tests.helpers import eurusd_spec


def s1_signal(symbol="EURUSD", direction="BUY", atr=0.0010,
              stop_mult=2.0, tp_mult=10.0) -> Signal:
    return Signal(
        strategy=config.S1, symbol=symbol, timeframe="D1", direction=direction,
        signal_bar_time=1736121600, signal_close_time=1736121600 + 86400,
        ref_close=1.10000, atr=atr, stop_atr_mult=stop_mult, tp_atr_mult=tp_mult,
    )


def s2_signal(symbol="EURUSD", direction="BUY", stop=1.09800, rr=1.5) -> Signal:
    return Signal(
        strategy=config.S2, symbol=symbol, timeframe="M15", direction=direction,
        signal_bar_time=1736121600, signal_close_time=1736121600 + 900,
        ref_close=1.10000, fixed_stop=stop, target_rr=rr,
        meta={"range_high": 1.10050, "range_low": 1.09800},
    )


def s3_signal(symbol="EURUSD", direction="BUY", stop=1.09850, tp=1.10150) -> Signal:
    return Signal(
        strategy=config.S3, symbol=symbol, timeframe="H1", direction=direction,
        signal_bar_time=1736121600, signal_close_time=1736121600 + 3600,
        ref_close=1.10000, fixed_stop=stop, fixed_tp=tp,
        atr=0.0010, meta={"extreme_low": stop + 0.0005, "extreme_high": tp,
                          "stop_atr_mult": 0.5},
    )


def fresh_account(balance=10000.0, sod=None, realized=0.0, positions=None) -> AccountState:
    return AccountState(balance=balance,
                        start_of_day_balance=balance if sod is None else sod,
                        realized_pnl_today=realized,
                        open_positions=list(positions or []))


class TestSpecAndCostHelpers(unittest.TestCase):
    def test_spec_from_mapping(self):
        info = {
            "point": 0.00001, "digits": 5, "trade_tick_size": 0.00001,
            "trade_tick_value": 1.0, "volume_min": 0.01, "volume_max": 50.0,
            "volume_step": 0.01, "trade_stops_level": 20, "spread": 8,
            "swap_long": -11.44, "swap_short": -2.64, "swap_mode": 1,
            "swap_rollover3days": 3,
        }
        spec = SymbolSpec.from_mt5_info("EURUSD", info)
        self.assertEqual(spec.symbol, "EURUSD")
        self.assertEqual(spec.stops_level, 20)
        self.assertEqual(spec.spread_points, 8.0)
        self.assertEqual(spec.volume_max, 50.0)
        self.assertEqual(spec.swap_mode, 1)
        self.assertAlmostEqual(spec.value_per_price_unit_per_lot, 100000.0)
        # roundtrip through dict
        self.assertEqual(SymbolSpec(**spec.to_dict()), spec)

    def test_fixed_spread_and_stress(self):
        spec = eurusd_spec(spread_points=8.0)
        self.assertAlmostEqual(fixed_spread_price(spec), 0.00008)
        self.assertAlmostEqual(fixed_spread_price(spec, stress=True), 0.00012)

    def test_slippage(self):
        spec = eurusd_spec()  # point 1e-5
        # 10% of spread 0.0001 = 0.00001 -> 1 point; minimum 1 point
        self.assertAlmostEqual(slippage_for_spread(spec, 0.0001), 0.00001)
        # wider spread: 10% of 0.0003 = 0.00003
        self.assertAlmostEqual(slippage_for_spread(spec, 0.0003), 0.00003)
        # tiny spread -> still minimum 1 point
        self.assertAlmostEqual(slippage_for_spread(spec, 0.00001), 0.00001)

    def test_position_open_risk(self):
        spec = eurusd_spec()
        # BUY 0.1 lot, stop 1.0980, bid 1.1000 -> 0.0020 * 0.1 * 100000 = $20
        self.assertAlmostEqual(
            position_open_risk("BUY", 0.1, 1.0980, bid=1.1000, ask=1.1001, spec=spec), 20.0)
        # SELL 0.1 lot, stop 1.1020, ask 1.1000 -> $20
        self.assertAlmostEqual(
            position_open_risk("SELL", 0.1, 1.1020, bid=1.0999, ask=1.1000, spec=spec), 20.0)
        # stop already beyond market -> floored at zero
        self.assertEqual(
            position_open_risk("BUY", 0.1, 1.1050, bid=1.1000, ask=1.1001, spec=spec), 0.0)
        self.assertEqual(
            position_open_risk("SELL", 0.1, 1.0900, bid=1.0999, ask=1.1000, spec=spec), 0.0)

    def test_swap_cost(self):
        spec = eurusd_spec()
        # -11.44 points/lot/night * 0.1 lot = -$1.144
        self.assertAlmostEqual(swap_cost("BUY", 0.1, spec, 1), -1.144)
        self.assertAlmostEqual(swap_cost("SELL", 0.1, spec, 1), -0.264)
        self.assertAlmostEqual(swap_cost("BUY", 0.1, spec, 3), -3.432)
        self.assertEqual(swap_cost("BUY", 0.1, spec, 0), 0.0)
        self.assertEqual(swap_cost("BUY", 0.1, eurusd_spec(swap_mode=0), 1), 0.0)

    def test_swap_cost_silver_tick_value(self):
        spec = SymbolSpec(symbol="XAGUSD", point=0.001, digits=3, tick_size=0.001,
                          tick_value=5.0, swap_long=-7.65, swap_short=1.97,
                          swap_mode=1, swap_rollover3days=3)
        # value per price unit per lot = 5000; -7.65 points * 0.001 * 5000 = -38.25/lot
        self.assertAlmostEqual(swap_cost("BUY", 0.1, spec, 1), -3.825)
        self.assertAlmostEqual(swap_cost("SELL", 0.1, spec, 1), 0.985)


class TestRiskGateApproval(unittest.TestCase):
    def setUp(self):
        self.spec = eurusd_spec()      # spread 10 points = 0.0001
        self.gate = RiskGate()

    def test_approved_sizing_and_levels(self):
        sig = s1_signal(atr=0.0010)
        bid, ask = 1.09990, 1.10000
        slip = 0.00001
        d = self.gate.evaluate(sig, self.spec, bid, ask, fresh_account(), slippage=slip)
        self.assertTrue(d.approved, d.message)
        self.assertEqual(d.entry_price, ask + slip)          # 1.10001
        self.assertAlmostEqual(d.stop_loss, 1.10001 - 0.0020, places=5)
        self.assertAlmostEqual(d.take_profit, 1.10001 + 0.0100, places=5)
        # budget = 10000 * 0.25% = $25; loss/lot = 0.0020/1e-5 * 1.0 = $200
        # lot = floor(25/200 / 0.01)*0.01 = 0.12; actual risk = $24
        self.assertAlmostEqual(d.lot, 0.12)
        self.assertAlmostEqual(d.risk_amount, 24.0)
        self.assertAlmostEqual(d.risk_budget, 25.0)
        self.assertAlmostEqual(d.reward_risk, 5.0, places=3)
        self.assertAlmostEqual(d.spread, 0.0001)
        self.assertAlmostEqual(d.spread_to_stop, 0.05)

    def test_sell_entry_and_levels(self):
        sig = s1_signal(direction="SELL", atr=0.0010)
        bid, ask = 1.09990, 1.10000
        d = self.gate.evaluate(sig, self.spec, bid, ask, fresh_account(), slippage=0.0)
        self.assertTrue(d.approved, d.message)
        self.assertEqual(d.entry_price, bid)
        self.assertAlmostEqual(d.stop_loss, bid + 0.0020, places=5)
        self.assertAlmostEqual(d.take_profit, bid - 0.0100, places=5)

    def test_spread_too_wide(self):
        sig = s1_signal(atr=0.0010)  # stop distance 0.0020 -> 10% = 0.0002
        bid, ask = 1.09780, 1.10000  # spread 0.0022 = 110% of stop
        d = self.gate.evaluate(sig, self.spec, bid, ask, fresh_account())
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "spread_too_wide")

    def test_spread_exactly_at_limit_is_allowed(self):
        sig = s1_signal(atr=0.0010)  # stop distance 0.0020; 10% = 0.0002
        # entry = ask; choose ask and bid so that spread = 0.0002 exactly,
        # zero slippage -> stop distance stays 0.0020 -> ratio 10% allowed
        d = self.gate.evaluate(sig, self.spec, bid=1.09980, ask=1.10000,
                               account=fresh_account(), slippage=0.0)
        self.assertTrue(d.approved, d.message)
        self.assertAlmostEqual(d.spread_to_stop, 0.10)

    def test_min_rr_rejected_for_s2(self):
        sig = s2_signal(rr=1.0)  # below S2 minimum 1.5
        d = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010, fresh_account())
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "min_rr")
        # correct 1.5 RR is approved
        ok = self.gate.evaluate(s2_signal(rr=1.5), self.spec, 1.10000, 1.10010,
                                fresh_account())
        self.assertTrue(ok.approved, ok.message)
        self.assertAlmostEqual(ok.reward_risk, 1.5, places=2)

    def test_min_rr_s3_reward_less_than_risk_rejected(self):
        # BUY entry ~1.10011; TP 1.10150 -> reward 0.00139;
        # stop 1.09850 -> risk 0.00161 -> RR < 1 -> reject
        sig = s3_signal(stop=1.09850, tp=1.10150)
        d = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010, fresh_account(),
                               slippage=0.00001)
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "min_rr")
        # reward >= risk is approved
        ok = self.gate.evaluate(s3_signal(stop=1.09850, tp=1.10250), self.spec,
                                1.10000, 1.10010, fresh_account(), slippage=0.00001)
        self.assertTrue(ok.approved, ok.message)

    def test_s1_ratio_survives_broker_rounding(self):
        # price 1.10000, ATR 0.000017 -> stop 2*ATR=0.000034, tp 10*ATR=0.00017
        # stops_level 0; rounding to 5 digits could shave RR below 5.0
        spec = eurusd_spec(stops_level=0)
        sig = s1_signal(atr=0.000017)
        d = self.gate.evaluate(sig, spec, 1.10000, 1.10001, fresh_account())
        # approve or reject only for genuine reasons, not rounding of 10/2 ratio
        if not d.approved:
            self.assertNotEqual(d.reason, "min_rr")

    def test_invalid_levels(self):
        # BUY with TP below entry
        sig = s3_signal(stop=1.09850, tp=1.09900)
        d = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010, fresh_account())
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "invalid_levels")
        # SELL: valid is TP < entry < SL; here SL (1.09900) is below entry (~1.10011) -> invalid
        bad = s3_signal(direction="SELL", stop=1.09900, tp=1.10100)
        d2 = self.gate.evaluate(bad, self.spec, 1.10000, 1.10010, fresh_account())
        self.assertFalse(d2.approved)
        self.assertEqual(d2.reason, "invalid_levels")

    def test_stop_too_close_to_broker_stops_level(self):
        spec = eurusd_spec(stops_level=200)  # 200 points = 0.0020
        sig = s1_signal(atr=0.0004)          # stop distance 0.0008 < 0.0020
        d = self.gate.evaluate(sig, spec, 1.10000, 1.10010, fresh_account())
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "stop_too_close")

    def test_min_lot_exceeds_risk(self):
        # balance $100 -> budget $0.25; stop distance 0.0020 -> min lot 0.01
        # risks 0.01 * $200 = $2.00 > $0.25 -> reject
        sig = s1_signal(atr=0.0010)
        d = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010,
                               fresh_account(balance=100.0))
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "min_lot_exceeds_risk")

    def test_invalid_quotes_and_balance(self):
        sig = s1_signal()
        self.assertEqual(self.gate.evaluate(sig, self.spec, 0, 1.1, fresh_account()).reason,
                         "invalid_quote")
        self.assertEqual(self.gate.evaluate(sig, self.spec, 1.1002, 1.1001,
                                            fresh_account()).reason, "invalid_quote")
        self.assertEqual(self.gate.evaluate(sig, self.spec, 1.1, 1.1001,
                                            fresh_account(balance=0.0)).reason,
                         "invalid_balance")


class TestRiskGatePortfolioLimits(unittest.TestCase):
    def setUp(self):
        self.spec = eurusd_spec()
        self.gate = RiskGate()

    def _pos(self, symbol, ccy_risk=10.0, strategy=config.S1):
        return PositionSnapshot(symbol=symbol, direction="BUY", strategy=strategy,
                                open_risk=ccy_risk)

    def test_max_open_positions(self):
        # Isolate the max-open rule by relaxing currency cap.
        gate = RiskGate(max_positions_per_currency=10)
        positions = [self._pos(sym) for sym in
                     ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD")]
        d = gate.evaluate(s1_signal("NZDUSD"), self.spec, 1.10000, 1.10010,
                          fresh_account(positions=positions))
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "max_open_positions")
        # 4 open -> allowed
        d2 = gate.evaluate(s1_signal("NZDUSD"), self.spec, 1.10000, 1.10010,
                           fresh_account(positions=positions[:4]))
        self.assertTrue(d2.approved, d2.message)

    def test_one_position_per_symbol(self):
        positions = [self._pos("EURUSD")]
        d = self.gate.evaluate(s3_signal(stop=1.09850, tp=1.10250), self.spec,
                               1.10000, 1.10010, fresh_account(positions=positions),
                               slippage=0.00001)
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "symbol_already_open")

    def test_max_two_per_currency(self):
        # Two open positions already expose USD -> new USD pair rejected
        positions = [self._pos("EURUSD"), self._pos("GBPUSD")]
        d = self.gate.evaluate(s1_signal("USDJPY"), self.spec, 1.10000, 1.10010,
                               fresh_account(positions=positions))
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "currency_exposure")
        # One USD position open (EURUSD) + one non-USD (AUDNZD) -> USDJPY allowed
        positions2 = [self._pos("EURUSD"), self._pos("AUDNZD")]
        d2 = self.gate.evaluate(s1_signal("USDJPY"), self.spec, 1.10000, 1.10010,
                                fresh_account(positions=positions2))
        self.assertTrue(d2.approved, d2.message)
        # Adding EURJPY when EUR & JPY counts are (1, 1) is allowed, but if
        # JPY already appears twice -> rejected
        positions3 = [self._pos("USDJPY"), self._pos("AUDJPY")]
        d3 = self.gate.evaluate(s1_signal("EURJPY"), self.spec, 1.10000, 1.10010,
                                fresh_account(positions=positions3))
        self.assertFalse(d3.approved)
        self.assertEqual(d3.reason, "currency_exposure")
        # A pair sharing BOTH legs with positions each under the limit:
        # USDJPY when USD appears twice is rejected
        positions4 = [self._pos("EURUSD"), self._pos("AUDUSD")]
        d4 = self.gate.evaluate(s1_signal("USDJPY"), self.spec, 1.10000, 1.10010,
                                fresh_account(positions=positions4))
        self.assertFalse(d4.approved)
        self.assertEqual(d4.reason, "currency_exposure")

    def test_daily_loss_limit_realized_plus_open_plus_new(self):
        # balance 10000 -> daily limit $200; new risk = $24 (0.12 lot)
        sig = s1_signal(atr=0.0010)
        # realized loss 180 + open 0 + new 24 = 204 > 200 -> reject
        d = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010,
                               fresh_account(realized=-180.0))
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "daily_loss_limit")
        self.assertAlmostEqual(d.daily_limit, 200.0)
        self.assertAlmostEqual(d.daily_used, 180.0)
        # realized loss 100 + open risk 80 + new 24 = 204 -> reject
        d2 = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010,
                                fresh_account(realized=-100.0,
                                              positions=[self._pos("GBPUSD", 80.0)]))
        self.assertFalse(d2.approved)
        self.assertEqual(d2.reason, "daily_loss_limit")
        # realized loss 100 + open risk 50 + new 24 = 174 <= 200 -> approve
        d3 = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010,
                                fresh_account(realized=-100.0,
                                              positions=[self._pos("GBPUSD", 50.0)]))
        self.assertTrue(d3.approved, d3.message)
        # profitable day: realized +500 does not consume budget
        d4 = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010,
                                fresh_account(realized=500.0))
        self.assertTrue(d4.approved, d4.message)
        self.assertAlmostEqual(d4.daily_used, 0.0)
        # negative open-risk values are ignored
        d5 = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010,
                                fresh_account(realized=-100.0,
                                              positions=[self._pos("GBPUSD", -50.0)]))
        self.assertTrue(d5.approved, d5.message)

    def test_daily_limit_uses_start_of_day_balance(self):
        # SOD balance 1000 -> limit $20 < new risk $24 -> reject even if
        # current balance is 10000 (e.g. deposits/intraday gains)
        sig = s1_signal(atr=0.0010)
        d = self.gate.evaluate(sig, self.spec, 1.10000, 1.10010,
                               fresh_account(balance=10000.0, sod=1000.0))
        self.assertFalse(d.approved)
        self.assertEqual(d.reason, "daily_loss_limit")


if __name__ == "__main__":
    unittest.main()
