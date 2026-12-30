# MTIS2 — Strategy Evaluation Engine

## WARNING: Paper-Trading Only

This repository contains the MTIS2 (Multi-Strategy Trading and Investment System) engine
for research and paper-trading purposes only. **LIVE TRADING IS NOT SUPPORTED.**

## Safety First

- All trading is paper-trading simulated only
- No live orders are sent to any broker or exchange
- Risk gates enforce per-trade limits (0.25% of balance per trade)
- Daily loss limits are strictly enforced
- News filters block trading during high-impact events
- Concentration checks prevent single-pair/year dominance

## System Overview

MTIS2 is a rebuilt trading system with three strategies:

- **daily_trend_breakout**: D1 trend following with ATR-based stops
- **london_breakout**: M15 London session range breakout
- **quiet_market_reversal**: H1 Bollinger Band reversal setups

### Core Components

- `config.py` — All strategy parameters and risk constants
- `indicators.py` — Wilder ATR/ADX, Bollinger Bands from first principles
- `risk.py` — Shared RiskGate with all mandate rules
- `execution.py` — PaperExecutionEngine + approval-gated demo path
- `scheduler.py` — Single-process paper scheduler with mutex
- `backtest.py` — Event-driven portfolio-level backtester
- `calendar.py` — MQL5.com economic calendar fetcher
- `journal.py`, `journal_store.py` — Additive SQLite journal migrations

## Unit Tests

123 tests across:

- Indicators (Wilder ATR/ADX, Bollinger, percentile)
- Timeutils (London conversion, swap units, DST)
- Strategies (S1 breakout, S2 London session, S3 quiet reversal)
- Risk gate math (spread, min RR, daily budget, exposure)
- Calendar (event parsing, news filter windows)
- Execution (paper trading, bench/gating, S1/S2/S3 signal flow)
- Journal store (additive migrations, trade open/close)
- Scheduler (single-instance lock, state persistence)

## Getting Started

```python
from mtis2 import config
from mtis2.execution import PaperExecutionEngine
from mtis2.calendar import EconomicCalendar

# Paper-trading only — no live orders
engine = PaperExecutionEngine(journal, specs, calendar=cal)
```

## Important Constraints

- Paper-trading mode only — live trading not supported
- Approval flag required for any demo-order paths
- All risk rules enforced by shared RiskGate
- Journal data preserved additively (no data loss)
- Economic calendar fetched from MQL5.com with retries

## Repository Structure

```
mtis2/
  config.py      — Strategy parameters and risk constants
  data.py        — Bounded chunked MT5 fetch + local cache
  indicators.py  — Wilder ATR/ADX, Bollinger Bands
  models.py      — Signal/Bar/direction models
  timeutils.py   — UTC/London conversion, swap counting
  symbols.py     — Currency exposure parsing
  calendar.py    — MQL5.com economic calendar
  strategies/    — Three pure signal modules
  risk.py        — Shared RiskGate
  execution.py   — PaperExecutionEngine + DemoOrderExecutor
  journal.py     — PnL, swap, R-multiple calculations
  journal_store.py — Additive SQLite migrations
  scheduler.py   — Single-process paper scheduler
  backtest.py    — Event-driven portfolio-level backtester

docs/            — Documentation and guides
scripts/         — Helper scripts and demos
tests/           — 123 unit tests across all modules
```

## Evaluating Performance

After paper-trading periods, the Evaluation Agent assesses strategies against:

- ≥200 out-of-sample trades per strategy
- profit factor ≥1.2 (with +50% stress test)
- better than random-entry comparison
- max drawdown <10%
- no single pair/year provides most profit

## Contact & Support

This system was developed for research and paper-trading purposes.
For live trading inquiries, proper authorization channels must be followed.

---

**Paper-trading only. No live trading capabilities.**