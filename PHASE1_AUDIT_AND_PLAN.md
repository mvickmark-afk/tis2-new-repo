# MTIS Phase 1 — Audit & Build Plan (2026-12-30)

## Safety actions completed
- Disabled scheduled tasks (verified `Status: Disabled`):
  - `MTIS Demo Trader` (old M15 `demo_trader.py`)
  - `MTIS 1-Min Trader` (old M1 `demo_trader_1m.py`)
  - `MTIS 5-Min Trader` (old M5 `demo_trader_5m.py`)
- Full backup: `C:\Users\hp\OneDrive\Documents\mtis-backup-20261230-130451` (296 files, includes `mtis_journal.db` and `mtis_journal_BACKUP.db`).
- No orders were sent. Account checked again after cleanup: **32516548 Deriv-Demo**, balance **$5,702.58**, **0 positions, 0 orders**.
- Journal untouched: **118 closed trades, total PnL −$4,301.56**.

## Old system retirement (done)
Archived 47 files to `deriv-mtis\archive\retired_20261230\`:
- Strategies module containing `MomentumTradingStrategy`, `PullbackEntriesStrategy`, `SupportResistanceReversalStrategy` (plus unused legacy strategy classes and `breakout_strategy.py`, `rsi_mean_reversion.py`).
- `decision_engine.py` + log, old traders (`demo_trader.py`, `demo_trader_1m.py`, `demo_trader_5m.py` and their logs), `score_strategies.py`, `strategy_status.json`, `reset_journal.py` (dangerous history-reset script), old backtest/walk-forward/scan/place/verify scripts that imported the retired strategies.
- Verified: **no active `.py` file references the retired classes, `score_strategies`, `decision_engine`, or the retired strategy modules** (only the archive contains them).
- Remaining active `.py` files are utilities only (diagnostics/reconcile scripts, MT5 integration, journal, analysis, config, my read-only audit helpers). No trading bot runs.

## Audit findings

### Reusable pieces
- `mt5_integration.py` — `MT5Connection` (terminal connect, symbol specs, ticks, margin calc, deal PnL, order send) and `MT5Bridge` (legacy execution with SL/TP validation, tick-value sizing, min-lot reject, daily realized-loss check). Reuse `MT5Connection`; `MT5Bridge` will be wrapped/superseded by the new risk gate because it lacks spread/slippage journaling, open-risk daily accounting, exposure caps and idempotency.
- `journal/trade_journal.py` — SQLite journal, additive schema. Journal row schema currently has 21 columns (incl. `strategy`, `position_id`) and a `strategy_scores` table. Old rows must stay; new columns/tables will be added additively.
- `analysis/technical_indicators.py` — indicator helpers exist, but ADX/ATR use simple rolling means, not Wilder smoothing. New strategies will use standard Wilder ATR/ADX and standard Bollinger (20, 2, population std), with unit tests; existing helpers won't be trusted blindly.

### Broker / environment
- Terminal `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe`; account **32516548 Deriv-Demo**, hedging mode, Algo Trading allowed at account level (terminal-level flag intermittently False; restart fixed responsiveness).
- Symbol specs (live): e.g. EURUSD spread 8 points, stops level 20 points, tick size 1e-5, tick value $1.0, vol min 0.01, swap mode 1 (points), swap long −11.44 / short −2.64; USDJPY tick value ≈ $0.615 per 0.001; USDCHF ≈ $1.152; XAUUSD spread 16 cents, tick value $1.0. Commission: no commission observed in the standard account; will verify against deal history and keep commission configurable.
- Terminal log shows local GMT+3; broker server offset (Deriv typically GMT+2/+3 with DST) must be verified empirically via tick-time vs UTC and encoded using `zoneinfo` (`Europe/London`) before Strategy 2 timing is trusted.

### History depth probes (read-only, EURUSD; remaining symbols TBD in Phase 3 preflight)
- D1: 4000 bars available back to **2014-03-02** (≈12.8 years) — meets 10+ years.
- H1: 45,000 bars back to **2019-10-03** (≈7.2 years) — exceeds 3+ years.
- M15: 80,000 bars back to **2023-10-11** (≈3.2 years) — exceeds 3+ years.
- Requests beyond limits (e.g. D1 5000, M15 100000) return invalid params or stall the terminal; terminal was restarted once and is healthy. Phase 2/3 will fetch in bounded, cached chunks (`data_cache/` + manifest with counts/hashes) and report per-symbol shortfalls.
- News calendar: **no historical high-impact economic calendar exists in the project**, and the installed MetaTrader5 Python API exposes no calendar functions (`calendar_value_history` absent). This is a **data gap** for Strategies 2 and 3. Options: user supplies a historical calendar CSV (UTC timestamp, currency, impact) or approves an external source. Until supplied, Phase 3 results for S2/S3 will be reported with the news filter **not applied** and that limitation stated; no demo orders for those strategies until the filter is available.

### Known defects to eliminate in the new system
- Old scoring deadlock (all benched → no closes → never recovers); old M1/M5 bots lacked the allow/bench gate.
- Shared daily cap breached by concurrent open positions (Dec 29: −$1,049.25 vs −$570.26 cap).
- No spread filter, no slippage/R journaling, no exposure caps, no idempotency across restarts.
- Ad-hoc scripts and multiple schedulers (now retired/disabled).

## Phase 2 build plan (after your approval)

New package `mtis2/`; old code stays archived; no orders in any phase until written approval after Phase 4.

1. `mtis2/config.py`
   - Pairs: all 17 current FX/metals symbols for S1 and broader sets ("AND MORE") for S2; S3 fixed to EURUSD, GBPUSD, USDJPY.
   - Risk: 0.25% per trade; min-lot skip; max 5 open; 1/symbol; ≤2 positions sharing any currency; daily 2% of start-of-day balance covering realized + open risk + new risk.
   - Per-strategy minimum R:R: S1 5.0 planned (10×ATR TP vs 2×ATR stop, trail may reduce), S2 1.5, S3 ≥1.0.
   - Costs: per-symbol spread (live tick for paper; backtest fixed current spread + stress +50%), commission 0 (calibrated), slippage model (adverse 10% of spread per fill, min 1 point; documented), swap from live symbol specs incl. rollover 3-day rule.
2. `mtis2/data.py` + cache
   - Fetch closed bars from MT5 in bounded chunks; cache D1/H1/M15 per symbol; freeze manifest (first/last bar, count, hash); report shortfalls; reserve final 6 months (2026-07-01 → 2026-12-30) untouched for OOS.
   - Broker→UTC→`Europe/London` conversion with DST handling, verified against live ticks.
3. `mtis2/indicators.py`
   - Wilder ATR(14/20), Wilder ADX(14), Bollinger(20,2), ranges/percentiles; unit-tested against hand-computed reference values.
4. Three pure signal modules (closed candles only, no order code):
   - `daily_trend_breakout.py` — D1 close > prior 20-candle high / < prior 20-candle low; SL 2×ATR(20) from fill; trail to 10-D1-bar low/high, only in favour, updated on completed bars; safety TP 10×ATR(20); enter next bar bid/ask.
   - `london_breakout.py` — London 00:00–07:00 range (M15); first M15 close outside range 08:00–11:00 London; stop opposite side; TP 1.5× actual risk from fill; skip if range > P80 of prior 60 daily ranges; one trade/pair/day; forced exit at 16:00 London.
   - `quiet_market_reversal.py` — H1 close outside BB(20,2), close back inside within 3 H1 candles, ADX(14) < 20; SL 0.5×ATR(14) beyond excursion extreme; TP = middle band; skip if reward < risk.
5. `mtis2/risk.py` + `mtis2/execution.py`
   - New `RiskGate` (spread ≤10% stop distance; sizing by tick value; min-lot skip; open/symbol/currency caps; daily budget = realized + open risk + new risk ≤2% start-of-day balance; per-strategy min R:R).
   - Execution reuses `MT5Connection` and `TradeJournal`; journal additive columns: `spread_at_entry`, `slippage`, `r_multiple`, `risk_amount`, `commission`, `swap`, `news_status`, `signal_bar_time`; new `paper_signals` table records every signal including skipped/benched reasons.
   - Demo-order path exists only behind an explicit written-approval flag; default is paper-record only.
6. `mtis2/scheduler.py`
   - One process for all strategies; Windows mutex + persistent idempotency keys (strategy, symbol, timeframe, signal bar, side); restart-safe (reload open positions + journal); benched strategies keep recording paper signals.
7. `mtis2/backtest.py`
   - Bar-by-bar simulator with intrabar SL/TP (if both in one bar → **SL loss**), spread, slippage, commission, swap, 0.25% sizing/min-lot skip, daily 2% shared budget, time exits.
   - Random-entry comparison: matched pairs/timestamps/exits/costs, 1,000 random-direction seeds; strategy must beat the 95th percentile of random runs.
8. `tests/` — `unittest` suite (pytest not installed): indicators, DST/London session conversion, each strategy's entry/exit/trail/skip rules, risk gate (cap math incl. open risk, spread filter, min-lot, exposure), backtester SL-priority, idempotency, paper-only no-order guard. Phase 2 stops after tests pass.

## Phase 3 backtest plan (after Phase 2 approval)
- Freeze data before 2026-07-01 for in-sample checks; run fixed parameters on full history and report **out-of-sample final 6 months (2026-07-01 → 2026-12-30)** separately. No parameter tuning on OOS; any proposed change logged and walk-forward tested.
- Report per strategy: trade count, PF, win rate, avg R, expectancy, max DD, spread+50% PF, random-entry percentile, profit concentration by pair/year, monthly returns, data coverage/shortfalls, news-filter gap.
- Pass = all criteria simultaneously on OOS after costs: ≥200 trades; PF ≥1.2; PF ≥1.2 with spread +50%; beats random benchmark (95th percentile); max DD <10%; no single pair/year supplies most profit. Otherwise report "insufficient evidence" or "fail".

## Phase 4 plan
- Only passing strategies are paper-traded for **6+ months** via the single scheduler (paper mode), recording every signal/trade in the journal; report after. Demo orders only after Phase 4 report and written approval.

## Open items needing your input
1. Historical high-impact news calendar for S2/S3: provide a CSV or approve a source; otherwise gap is reported and news filter is not applied in Phase 3.
2. Confirm the single-scheduler paper phase should start only after Phase 3 pass results are reviewed.
3. Confirm "final 6 months untouched" means OOS = 2026-07-01 → 2026-12-30 (current date 2026-12-30).
