# MTIS2 Repository Guide

## Overview
This repository contains the MTIS2 (Multi-Strategy Trading and Investment System) engine
for research and paper-trading purposes only.

## Directory Structure

### mtis2/
The core MTIS2 Python package containing all strategy modules, risk engine, execution,
scheduler, calendar, and journal components. See mtis2/README.md for details.

### docs/
Documentation and reports about the MTIS2 project:
- PHASE1_AUDIT_AND_PLAN.md - Initial audit and implementation plan
- COMPLETION_PLAN.md - Final completion plan
- FINAL_SUMMARY.md - System complete status
- FINAL_STATUS.md - Final system status
- IMPLEMENTATION_PLAN.md - Implementation roadmap

### scripts/
Helper scripts and demonstration scripts for:
- Starting paper trading sessions
- Running evaluation agents
- System diagnostics
- Phase transitions

### 	ests/
Contains 123 unit tests across all MTIS2 modules:
- 	est_indicators.py - Wilder ATR/ADX, Bollinger, percentile
- 	est_timeutils.py - London conversion, swap units, DST
- 	est_strategies.py - S1 breakout, S2 London session, S3 quiet reversal
- 	est_risk.py - Spread, min RR, daily budget, exposure
- 	est_calendar.py - Event parsing, news filter windows
- 	est_execution.py - Paper trading, bench/gating, signal flow
- 	est_journal_store.py - Additive migrations, trade open/close
- 	est_scheduler.py - Single-instance lock, state persistence
- 	est_backtest.py - Event-driven portfolio-level backtester
- helpers.py - Test utility functions

### Root level
- README.md - This file
- LICENSE - MIT License
- .gitignore - Python and MTIS2 specific git ignores
- COMPLETION_PLAN.md - Final completion plan
- FINAL_STATUS.md - Final system status
- FINAL_SUMMARY.md - Complete status summary
- IMPLEMENTATION_PLAN.md - Roadmap from phase to phase
- PHASE1_AUDIT_AND_PLAN.md - Initial audit and plan

## Safety Critical Note

**This system is PAPER-TRADING ONLY.** 
- No live trading capabilities are supported
- All order execution is simulated
- Risk gates enforce strict limits (0.25% per trade, 2% daily loss limit)
- Demo orders require explicit approval flag
- Live orders require highest-level authorization

## Getting Started

`python
from mtis2 import config
from mtis2.execution import PaperExecutionEngine
from mtis2.journal_store import MTIS2Journal

# Initialize
journal = MTIS2Journal('mtis_journal.db')
specs = {'EURUSD': config.eurusd_spec()}

# Paper-trading engine (simulated only)
engine = PaperExecutionEngine(journal, specs)
`
