"""Central configuration for MTIS2 (Phase 2).

All strategy parameters are exactly as specified in the mandate.  Nothing in the
trading logic should hard-code a number that belongs here.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = Path(__file__).resolve().parent
CACHE_DIR = PACKAGE_DIR / "data_cache"
BARS_DIR = CACHE_DIR / "bars"
CALENDAR_DIR = CACHE_DIR / "calendar"
SYMBOL_SPECS_FILE = CACHE_DIR / "symbol_specs.json"
JOURNAL_DB = PROJECT_ROOT / "mtis_journal.db"
STATE_DB = CACHE_DIR / "mtis2_state.db"
DEMO_APPROVAL_FLAG = PACKAGE_DIR / "DEMO_ORDER_APPROVAL.flag"

# ---------------------------------------------------------------------------
# Strategy identities
# ---------------------------------------------------------------------------
S1 = "daily_trend_breakout"
S2 = "london_breakout"
S3 = "quiet_market_reversal"
STRATEGIES = (S1, S2, S3)
STRATEGY_TIMEFRAME = {S1: "D1", S2: "M15", S3: "H1"}
TIMEFRAME_SECONDS = {"D1": 86400, "H1": 3600, "M15": 900}

# Universe.  Lists are explicit so backtests and the scheduler agree.
S1_SYMBOLS = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD",
    "EURGBP", "EURJPY", "GBPJPY", "AUDJPY", "CADJPY", "CHFJPY", "EURCHF",
    "EURAUD", "XAUUSD", "XAGUSD",
]
S2_SYMBOLS = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD",
    "EURGBP", "EURJPY", "GBPJPY", "EURCHF", "EURAUD", "AUDJPY", "CADJPY",
    "CHFJPY",
]
S3_SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY"]

STRATEGY_SYMBOLS = {S1: S1_SYMBOLS, S2: S2_SYMBOLS, S3: S3_SYMBOLS}

# Strategy lifecycle state.  "active" = may open paper trades (and demo orders
# only after written approval); "benched" = records paper signals only.
# Phase 2/3 default is benched for everything until Phase 3 results are approved.
STRATEGY_STATUS = {S1: "benched", S2: "benched", S3: "benched"}

# ---------------------------------------------------------------------------
# Shared risk rules (mandate)
# ---------------------------------------------------------------------------
RISK_PER_TRADE = 0.0025            # 0.25 % of balance per trade
MAX_OPEN_POSITIONS = 5
MAX_POSITIONS_PER_SYMBOL = 1
MAX_POSITIONS_PER_CURRENCY = 2
DAILY_LOSS_LIMIT_PCT = 0.02        # 2 % of start-of-day balance (shared)
MAX_SPREAD_TO_STOP = 0.10          # skip if spread > 10 % of stop distance
NEWS_WINDOW_MINUTES = 30           # +/- 30 minutes around high-impact news

# Per-strategy minimum reward:risk enforced by the risk gate.
STRATEGY_MIN_RR = {
    S1: 5.0,   # 10 x ATR target vs 2 x ATR stop
    S2: 1.5,
    S3: 1.0,   # S3 also explicitly skips reward < risk
}

# ---------------------------------------------------------------------------
# Strategy parameters (exactly as written in the mandate)
# ---------------------------------------------------------------------------
# S1 — Daily Trend Breakout
S1_LOOKBACK = 20
S1_ATR_PERIOD = 20
S1_STOP_ATR_MULT = 2.0
S1_TP_ATR_MULT = 10.0
S1_TRAIL_LOOKBACK = 10

# S2 — London Breakout (M15, all session times Europe/London)
S2_RANGE_START = dt.time(0, 0)
S2_RANGE_END = dt.time(7, 0)
S2_ENTRY_START = dt.time(8, 0)
S2_ENTRY_END = dt.time(11, 0)
S2_EXIT_TIME = dt.time(16, 0)
S2_RANGE_BARS_REQUIRED = 28       # 28 x M15 bars in [00:00, 07:00)
S2_RANGE_LOOKBACK_DAYS = 60       # previous 60 valid daily ranges
S2_RANGE_WIDTH_PERCENTILE = 80.0
S2_TARGET_RR = 1.5
LONDON_TZ_NAME = "Europe/London"

# S3 — Quiet-Market Reversal (H1)
S3_BB_PERIOD = 20
S3_BB_STD = 2.0
S3_ADX_PERIOD = 14
S3_ADX_MAX = 20.0
S3_ATR_PERIOD = 14
S3_STOP_ATR_MULT = 0.5
S3_MAX_BARS_TO_REENTER = 3

# ---------------------------------------------------------------------------
# Costs / backtest assumptions (Phase 1 approved plan)
# ---------------------------------------------------------------------------
SLIPPAGE_SPREAD_FRACTION = 0.10    # adverse slippage = 10 % of spread ...
SLIPPAGE_MIN_POINTS = 1            # ... with a minimum of 1 point
SPREAD_STRESS_MULT = 1.5           # spread +50 % stress run
COMMISSION_PER_LOT_ROUND_TURN = 0.0  # no commission observed on Deriv standard
DEFAULT_SPREAD_STRESS = False

# Reserved untouched out-of-sample window (final 6 months).
OOS_START = dt.datetime(2026, 7, 1, tzinfo=dt.timezone.utc)
OOS_END = dt.datetime(2026, 12, 30, 23, 59, 59, tzinfo=dt.timezone.utc)
# In-sample period start (D1 history reaches 2014-03; H1 reaches 2019-10;
# M15 reaches 2023-10 — coverage differs per timeframe and is reported).
IN_SAMPLE_START = dt.datetime(2014, 1, 1, tzinfo=dt.timezone.utc)

# Calendar cache range (must cover all strategy data, including H1 back to 2019).
CALENDAR_START = dt.date(2019, 1, 1)
CALENDAR_END = dt.date(2026, 12, 31)

# Symbols whose currency codes are monitored by the news filter.
NEWS_CURRENCIES = ("USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD")

# Currencies considered for exposure accounting (derived from symbol names).
# XAU/XAG are treated as their own "currency" (metal) for exposure purposes.
CURRENCY_CODES = ("USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD",
                  "XAU", "XAG")

# Broker time: empirically verified that Deriv-MT5 bar/tick timestamps follow
# UTC year-round (summer Sunday open 21:00 UTC, winter 22:00 UTC; MQL5
# TimeTradeServer() == TimeGMT() on 2026-12-30).  Stored here for documentation
# and for data.py validation.
SERVER_TZ_IS_UTC = True

# Magic number for any future demo orders (kept identical to legacy MTIS magic).
MTIS_MAGIC = 0xABCD1234

# Paper account configuration (Phase 4 paper phase uses the demo balance as seed).
PAPER_INITIAL_BALANCE = 5702.58
