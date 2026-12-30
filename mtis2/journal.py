"""Accounting helpers: PnL, swap, R-multiple."""
from __future__ import annotations

from . import config
from .models import direction_sign
from .risk import SymbolSpec, swap_cost
from .timeutils import swap_units


def gross_pnl(direction: str, entry_price: float, exit_price: float,
              lot: float, spec: SymbolSpec) -> float:
    d = direction_sign(direction)
    return d * (float(exit_price) - float(entry_price)) * float(lot) * spec.value_per_price_unit_per_lot


def trade_swap(direction: str, lot: float, spec: SymbolSpec,
               entry_ts: int, exit_ts: int) -> float:
    units = swap_units(entry_ts, exit_ts, spec.swap_rollover3days)
    return swap_cost(direction, lot, spec, units)


def net_pnl(direction: str, entry_price: float, exit_price: float,
            lot: float, spec: SymbolSpec, entry_ts: int, exit_ts: int,
            commission: float = 0.0) -> dict:
    """Return dict(gross, swap, commission, net)."""
    gross = gross_pnl(direction, entry_price, exit_price, lot, spec)
    swap = trade_swap(direction, lot, spec, entry_ts, exit_ts)
    comm = float(commission)
    return {"gross": gross, "swap": swap, "commission": comm,
            "net": gross + swap - comm}


def r_multiple(net: float, risk_amount: float) -> float:
    if risk_amount is None or risk_amount <= 0:
        return 0.0
    return float(net) / float(risk_amount)


def default_commission(lot: float) -> float:
    return float(config.COMMISSION_PER_LOT_ROUND_TURN) * float(lot)
