# Complete Upgrade Summary

## 1) Paper dashboard/account
- Starting balance, realized balance, live equity.
- Realized/unrealized P&L and separate equity/realized ROI.
- Original/remaining position size, remaining notional and R progress.
- Partial target, break-even/trailing state, recent closed trades.
- Profit factor, expectancy and max drawdown; live open-position equity drawdown is tracked too.

## 2) Trade management
- Direction-correct BUY/SELL partial TP.
- Default 50% partial close at 1R.
- Break-even stop at configurable R threshold.
- One-way profit-protecting trailing stop.
- Partial realized P&L credited immediately; remaining size tracked separately.
- Legacy paper state migrated atomically.

## 3) Entry quality
- Stable signal no longer means immediate entry.
- Pending setup waits for pullback/retest and confirmation.
- Completed 5m/15m alignment check.
- Max chase, invalidation and expiry guards.
- Pending/stable state survives restart.

## 4) Backtest/tuning
- Timestamp-aligned, fully closed multi-timeframe candles only.
- 5m execution when available.
- Existing position is processed before a new 1h close decision.
- Conservative same-bar rule: if stop and profit are both touched, stop is assumed first.
- Break-even/trailing changes made inside a candle take effect on later bars, avoiding intrabar lookahead.
- Expectancy, average R, profit factor, ROI and drawdown metrics.
- Chronological 70/30 tuner with minimum-sample guard; live settings are never auto-changed from an insufficient sample.
- Public historical backfill tool and `--limit` CLI support.

## 5) Logging/journal
- SQLite + CSV signal journal with reason/action.
- SQLite + CSV trade-event journal with event reason, entry/exit price, quantity, P&L and balance.
- OPEN, PARTIAL_TP, BREAK_EVEN, TRAILING_STOP and CLOSE events.

## 6) Long-run validation
- Persistent paper account and runtime heartbeat.
- Offline/stopped gaps are not credited as active validation runtime.
- Gates for active hours, sample size, PF, drawdown, expectancy and realized ROI.
- Validation never auto-enables real-money trading.
- Optional PowerShell supervisor restarts the bot only after abnormal process exit.

## Additional reliability work
- Paper mode no longer requires Binance API keys.
- Current/incomplete Binance candles excluded from live strategy calculations.
- Indicator calculations use causal pandas-only implementations; no `pandas_ta` dependency.
- Canonical `data/market_data.db` used throughout.
- BUY/SELL risk levels and execution-safety checks remain direction-correct.
- Current paper position from the latest upload is preserved.
- Test suite includes core direction/safety, persistence migration, entry retest/confirmation, trade management, causal indicators, no-lookahead candle visibility, journaling, live drawdown and runtime accounting.

## Advanced confluence upgrade
- Added causal confirmed-swing market structure and BOS analysis.
- Added equal-high/equal-low liquidity maps and liquidity-sweep/rejection detection.
- Added ICT-style completed-candle fair-value gaps.
- Added confirmed-swing Fibonacci retracement/value zones and extensions.
- Added a deliberately low-weight Elliott-style swing heuristic rather than subjective forced wave labels.
- Added an OHLCV pressure/absorption proxy and clearly labels it as a proxy, not true footprint data.
- Advanced confluence defaults to OBSERVE mode so it cannot alter the current paper strategy during the initial validation period.
- Optional GATE mode may only block a strongly contradicted entry; it cannot reverse the trade side.
- Optional WEIGHT mode only adjusts confidence within a small configured cap.
- Added `advanced_signals.csv`, SQLite advanced journal columns, and `run_advanced_review.ps1`.
- Backtest uses the same advanced decision wrapper, so GATE/WEIGHT can be evaluated causally before live paper use.
