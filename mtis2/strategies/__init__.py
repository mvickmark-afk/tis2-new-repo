"""Strategy registry."""
from .daily_trend_breakout import DailyTrendBreakout
from .london_breakout import LondonBreakout
from .quiet_market_reversal import QuietMarketReversal

from .. import config

STRATEGY_CLASSES = {
    config.S1: DailyTrendBreakout,
    config.S2: LondonBreakout,
    config.S3: QuietMarketReversal,
}

__all__ = ["DailyTrendBreakout", "LondonBreakout", "QuietMarketReversal",
           "STRATEGY_CLASSES", "make_strategy"]


def make_strategy(strategy_name: str, symbol: str):
    try:
        cls = STRATEGY_CLASSES[strategy_name]
    except KeyError:
        raise ValueError(f"unknown strategy {strategy_name!r}") from None
    return cls(symbol)
