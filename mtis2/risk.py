"""Shared risk gate and position sizing for MTIS2.

All mandate risk rules are enforced here in one place:
- every order must have valid SL and TP on the correct side, beyond broker stops
  level;
- skip if spread > 10 % of stop distance;
- per-strategy minimum reward:risk;
- 0.25 % of balance risk per trade; skip if minimum lot risks more;
- max 5 open positions overall, 1 per symbol, max 2 sharing any currency;
- daily 2 % of start-of-day balance shared by all strategies covering realized
  loss + open risk + new risk.
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

from . import config
from .models import Signal, resolve_levels, direction_sign
from .symbols import symbol_currencies


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    point: float
    digits: int
    tick_size: float
    tick_value: float
    volume_min: float = 0.01
    volume_max: float = 100.0
    volume_step: float = 0.01
    stops_level: int = 0
    spread_points: float = 0.0
    swap_long: float = 0.0
    swap_short: float = 0.0
    swap_mode: int = 0
    swap_rollover3days: int = 3

    @property
    def value_per_price_unit_per_lot(self) -> float:
        if self.tick_size <= 0 or self.tick_value <= 0:
            return 0.0
        return self.tick_value / self.tick_size

    @classmethod
    def from_mt5_info(cls, symbol: str, info: Any) -> "SymbolSpec":
        def g(name: str, default: Any = 0) -> Any:
            if isinstance(info, Mapping):
                return info.get(name, default)
            return getattr(info, name, default)

        point = float(g("point", 0.0) or 0.0)
        tick_size = float(g("trade_tick_size", 0.0) or point)
        tick_value = float(g("trade_tick_value", 0.0) or 0.0)
        return cls(
            symbol=symbol,
            point=point,
            digits=int(g("digits", 5)),
            tick_size=tick_size,
            tick_value=tick_value,
            volume_min=float(g("volume_min", 0.01) or 0.01),
            volume_max=float(g("volume_max", 100.0) or 0.0),
            volume_step=float(g("volume_step", 0.01) or 0.01),
            stops_level=int(g("trade_stops_level", 0) or g("stops_level", 0) or 0),
            spread_points=float(g("spread", 0.0) or 0.0),
            swap_long=float(g("swap_long", 0.0) or 0.0),
            swap_short=float(g("swap_short", 0.0) or 0.0),
            swap_mode=int(g("swap_mode", 0) or 0),
            swap_rollover3days=int(g("swap_rollover3days", g("swap_rollover3_days", 3)) or 0),
        )

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass(frozen=True)
class PositionSnapshot:
    """Minimal view of an open position for shared risk accounting."""
    symbol: str
    direction: str
    strategy: str
    open_risk: float
    lot: float = 0.0
    entry_price: float = 0.0
    stop_loss: float = 0.0
    take_profit: float = 0.0


@dataclass
class AccountState:
    balance: float
    start_of_day_balance: float
    realized_pnl_today: float = 0.0
    open_positions: List[PositionSnapshot] = field(default_factory=list)


@dataclass
class RiskDecision:
    approved: bool
    reason: str = "ok"
    message: str = ""
    lot: Optional[float] = None
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    risk_amount: Optional[float] = None
    risk_budget: Optional[float] = None
    stop_distance: Optional[float] = None
    spread: Optional[float] = None
    spread_to_stop: Optional[float] = None
    reward_risk: Optional[float] = None
    min_rr: Optional[float] = None
    loss_per_lot: Optional[float] = None
    slippage: float = 0.0
    daily_limit: Optional[float] = None
    daily_used: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


# ---------------------------------------------------------------------------
# Cost helpers
# ---------------------------------------------------------------------------
def fixed_spread_price(spec: SymbolSpec, stress: bool = False) -> float:
    mult = config.SPREAD_STRESS_MULT if stress else 1.0
    return float(spec.spread_points) * float(spec.point) * mult


def slippage_for_spread(spec: SymbolSpec, spread_price: float) -> float:
    """Adverse slippage per fill: 10 % of spread, minimum 1 point."""
    return max(config.SLIPPAGE_SPREAD_FRACTION * float(spread_price),
               config.SLIPPAGE_MIN_POINTS * float(spec.point))


def position_open_risk(direction: str, lot: float, stop_loss: float,
                       bid: float, ask: float, spec: SymbolSpec) -> float:
    """Forward loss from current market price to the current stop (floored 0)."""
    vppu = float(lot) * spec.value_per_price_unit_per_lot
    if str(direction).upper() == "BUY":
        return max(0.0, (float(bid) - float(stop_loss)) * vppu)
    return max(0.0, (float(stop_loss) - float(ask)) * vppu)


def swap_cost(direction: str, lot: float, spec: SymbolSpec,
              units: int) -> float:
    """Swap for ``units`` overnight charges (positive = credit, negative = cost).

    swap_mode 1 (SYMBOL_SWAP_MODE_POINTS): swap is quoted in points and
    converted to account currency with tick value.  swap_mode 0 = disabled.
    Mode 4 (currency deposit) is treated as direct account currency per lot.
    Unknown modes return 0 and are reported by data/spec preflight.
    """
    if units <= 0 or spec.swap_mode == 0:
        return 0.0
    raw = spec.swap_long if str(direction).upper() == "BUY" else spec.swap_short
    if spec.swap_mode == 1:
        # points -> price -> account currency per lot
        return float(raw) * spec.point * spec.value_per_price_unit_per_lot * lot * units
    if spec.swap_mode == 4:
        return float(raw) * lot * units
    return 0.0


# ---------------------------------------------------------------------------
# Risk gate
# ---------------------------------------------------------------------------
class RiskGate:
    def __init__(self,
                 risk_per_trade: float = config.RISK_PER_TRADE,
                 max_open_positions: int = config.MAX_OPEN_POSITIONS,
                 max_positions_per_symbol: int = config.MAX_POSITIONS_PER_SYMBOL,
                 max_positions_per_currency: int = config.MAX_POSITIONS_PER_CURRENCY,
                 daily_loss_limit: float = config.DAILY_LOSS_LIMIT_PCT,
                 max_spread_to_stop: float = config.MAX_SPREAD_TO_STOP,
                 min_rr_by_strategy: Optional[Mapping[str, float]] = None):
        self.risk_per_trade = risk_per_trade
        self.max_open_positions = max_open_positions
        self.max_positions_per_symbol = max_positions_per_symbol
        self.max_positions_per_currency = max_positions_per_currency
        self.daily_loss_limit = daily_loss_limit
        self.max_spread_to_stop = max_spread_to_stop
        self.min_rr_by_strategy = dict(min_rr_by_strategy or config.STRATEGY_MIN_RR)

    @staticmethod
    def _reject(reason: str, message: str, **kw: Any) -> RiskDecision:
        return RiskDecision(approved=False, reason=reason, message=message, **kw)

    def size_position(self, risk_budget: float, stop_distance: float,
                      spec: SymbolSpec) -> tuple[Optional[float], Optional[float], Optional[float], str, str]:
        """Return (lot, actual_risk, loss_per_lot, error_code, error_message)."""
        if spec.tick_size <= 0 or spec.tick_value <= 0:
            return None, None, None, "invalid_spec", "tick size/value unavailable"
        loss_per_lot = stop_distance / spec.tick_size * spec.tick_value
        if loss_per_lot <= 0 or not math.isfinite(loss_per_lot):
            return None, None, None, "invalid_levels", "stop distance is zero"
        step = spec.volume_step or 0.01
        vmin = spec.volume_min or step
        vmax = spec.volume_max or 0.0
        raw_lot = risk_budget / loss_per_lot
        lot = math.floor(raw_lot / step + 1e-9) * step
        lot = round(lot, 8)
        if lot < vmin:
            min_risk = vmin * loss_per_lot
            if min_risk > risk_budget * (1.0 + 1e-9):
                return None, None, loss_per_lot, "min_lot_exceeds_risk", (
                    f"min lot {vmin} would risk ${min_risk:.2f}, above budget ${risk_budget:.2f}")
            lot = vmin
        if vmax and lot > vmax:
            lot = vmax
        actual_risk = lot * loss_per_lot
        if actual_risk > risk_budget * (1.0 + 1e-9):
            return None, None, loss_per_lot, "min_lot_exceeds_risk", (
                f"actual risk ${actual_risk:.2f} exceeds budget ${risk_budget:.2f}")
        return lot, actual_risk, loss_per_lot, "", ""

    def evaluate(self, signal: Signal, spec: SymbolSpec, bid: float, ask: float,
                 account: AccountState, slippage: float = 0.0) -> RiskDecision:
        bid, ask, slippage = float(bid), float(ask), float(slippage or 0.0)
        if not (math.isfinite(bid) and math.isfinite(ask) and math.isfinite(slippage)):
            return self._reject("invalid_quote", "non-finite quote")
        if bid <= 0 or ask <= 0 or ask < bid or slippage < 0:
            return self._reject("invalid_quote", f"invalid bid/ask {bid}/{ask}")
        try:
            dsign = direction_sign(signal.direction)
        except ValueError as exc:
            return self._reject("invalid_signal", str(exc))
        entry = ask + slippage if dsign > 0 else bid - slippage
        if entry <= 0:
            return self._reject("invalid_quote", "entry price is not positive")
        spread = ask - bid

        # Resolve SL/TP against the expected fill and round to broker digits.
        try:
            raw_sl, raw_tp = resolve_levels(signal, entry)
        except ValueError as exc:
            return self._reject("invalid_levels", str(exc), entry_price=entry)
        if not (math.isfinite(raw_sl) and math.isfinite(raw_tp)):
            return self._reject("invalid_levels", "non-finite SL/TP", entry_price=entry)
        sl = round(float(raw_sl), spec.digits)
        tp = round(float(raw_tp), spec.digits)

        if dsign > 0:
            if not (sl < entry < tp):
                return self._reject("invalid_levels",
                                    f"BUY requires SL < entry < TP (SL {sl}, entry {entry}, TP {tp})",
                                    entry_price=entry, stop_loss=sl, take_profit=tp)
        else:
            if not (tp < entry < sl):
                return self._reject("invalid_levels",
                                    f"SELL requires TP < entry < SL (TP {tp}, entry {entry}, SL {sl})",
                                    entry_price=entry, stop_loss=sl, take_profit=tp)

        stop_distance = abs(entry - sl)
        reward_distance = abs(tp - entry)
        if stop_distance <= 0 or reward_distance <= 0:
            return self._reject("invalid_levels", "zero stop or target distance",
                                entry_price=entry, stop_loss=sl, take_profit=tp)
        min_dist = float(spec.stops_level) * float(spec.point)
        if stop_distance < min_dist - 1e-12 or reward_distance < min_dist - 1e-12:
            return self._reject(
                "stop_too_close",
                f"SL/TP distance below broker stops level ({min_dist:g})",
                entry_price=entry, stop_loss=sl, take_profit=tp,
                stop_distance=stop_distance)

        spread_to_stop = spread / stop_distance if stop_distance > 0 else float("inf")
        if spread > self.max_spread_to_stop * stop_distance + 1e-12:
            return self._reject(
                "spread_too_wide",
                f"spread {spread:g} is {spread_to_stop:.1%} of stop distance "
                f"(limit {self.max_spread_to_stop:.0%})",
                entry_price=entry, stop_loss=sl, take_profit=tp,
                stop_distance=stop_distance, spread=spread,
                spread_to_stop=spread_to_stop)

        min_rr = float(self.min_rr_by_strategy.get(signal.strategy, 0.0))
        reward_risk = reward_distance / stop_distance
        # S1/S2 targets are derived from the stop distance (10ATR/2ATR, 1.5R), so
        # independent broker-digit rounding of SL and TP can shave a fraction of a
        # point off the ratio.  Allow only that rounding error for S1/S2.  For S3
        # the rule is "skip if reward < risk" on the actual band/stop levels, so
        # the comparison is strict (tolerance = 0).
        tol = 0.0
        if signal.strategy != config.S3:
            step = 10.0 ** (-int(spec.digits))
            tol = step * (1.0 + min_rr) / (2.0 * stop_distance) * 1.05 + 1e-9
        if reward_risk < min_rr - tol:
            return self._reject(
                "min_rr",
                f"reward:risk {reward_risk:.3f} below minimum {min_rr:g}",
                entry_price=entry, stop_loss=sl, take_profit=tp,
                stop_distance=stop_distance, spread=spread,
                spread_to_stop=spread_to_stop, reward_risk=reward_risk,
                min_rr=min_rr)

        # Account and portfolio caps.
        balance = float(account.balance)
        sod = float(account.start_of_day_balance)
        if not (math.isfinite(balance) and balance > 0 and math.isfinite(sod) and sod > 0):
            return self._reject("invalid_balance", "balance/start-of-day balance must be positive")

        open_positions = list(account.open_positions)
        if len(open_positions) >= self.max_open_positions:
            return self._reject(
                "max_open_positions",
                f"max open positions reached ({len(open_positions)}/{self.max_open_positions})",
                entry_price=entry, stop_loss=sl, take_profit=tp)

        same_symbol = sum(1 for p in open_positions if p.symbol == signal.symbol)
        if same_symbol >= self.max_positions_per_symbol:
            return self._reject(
                "symbol_already_open",
                f"{signal.symbol} already has an open position",
                entry_price=entry, stop_loss=sl, take_profit=tp)

        try:
            new_ccys = set(symbol_currencies(signal.symbol))
        except ValueError as exc:
            return self._reject("invalid_signal", str(exc))
        ccy_counts: Dict[str, int] = {}
        for p in open_positions:
            try:
                p_ccys = set(symbol_currencies(p.symbol))
            except ValueError:
                continue
            for c in p_ccys:
                ccy_counts[c] = ccy_counts.get(c, 0) + 1
        for ccy in sorted(new_ccys):
            if ccy_counts.get(ccy, 0) >= self.max_positions_per_currency:
                return self._reject(
                    "currency_exposure",
                    f"currency {ccy} already in {ccy_counts.get(ccy, 0)} open positions "
                    f"(limit {self.max_positions_per_currency})",
                    entry_price=entry, stop_loss=sl, take_profit=tp)

        # Position sizing.
        risk_budget = balance * self.risk_per_trade
        lot, actual_risk, loss_per_lot, err_code, err_msg = self.size_position(
            risk_budget, stop_distance, spec)
        if err_code:
            return self._reject(err_code, err_msg, entry_price=entry,
                                stop_loss=sl, take_profit=tp,
                                risk_budget=risk_budget, stop_distance=stop_distance,
                                spread=spread, spread_to_stop=spread_to_stop,
                                reward_risk=reward_risk, min_rr=min_rr,
                                loss_per_lot=loss_per_lot, slippage=slippage)

        # Shared daily loss budget: realized loss + open risk + new risk <= 2 % SOD.
        daily_limit = sod * self.daily_loss_limit
        realized_loss = max(0.0, -float(account.realized_pnl_today or 0.0))
        open_risk = sum(max(0.0, float(p.open_risk or 0.0)) for p in open_positions)
        daily_used = realized_loss + open_risk
        assert actual_risk is not None and lot is not None
        if daily_used + actual_risk > daily_limit + 1e-9:
            return self._reject(
                "daily_loss_limit",
                f"daily budget exceeded: realized loss {realized_loss:.2f} + open risk "
                f"{open_risk:.2f} + new risk {actual_risk:.2f} > limit {daily_limit:.2f}",
                lot=lot, entry_price=entry, stop_loss=sl, take_profit=tp,
                risk_amount=actual_risk, risk_budget=risk_budget,
                stop_distance=stop_distance, spread=spread,
                spread_to_stop=spread_to_stop, reward_risk=reward_risk,
                min_rr=min_rr, loss_per_lot=loss_per_lot, slippage=slippage,
                daily_limit=daily_limit, daily_used=daily_used)

        return RiskDecision(
            approved=True, reason="ok", message="approved",
            lot=lot, entry_price=entry, stop_loss=sl, take_profit=tp,
            risk_amount=actual_risk, risk_budget=risk_budget,
            stop_distance=stop_distance, spread=spread,
            spread_to_stop=spread_to_stop, reward_risk=reward_risk,
            min_rr=min_rr, loss_per_lot=loss_per_lot, slippage=slippage,
            daily_limit=daily_limit, daily_used=daily_used,
        )
