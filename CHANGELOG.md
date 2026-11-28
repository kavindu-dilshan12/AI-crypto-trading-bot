# Changelog

All notable changes to the AI Multi-Asset Trading Bot project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [2.0.0] - 2026-11-28

### Added
- **Multi-Process Concurrency Architecture:** Decoupled continuous trading engine (`run_multi_coin.py`) and interactive Telegram assistant (`run_telegram_assistant.py`) into independent, fault-tolerant processes.
- **Dynamic 50-Asset Watchlist Engine:** Persistent SQLite store tracking up to 50 user-requested crypto assets with FIFO eviction, rotating batch monitoring, and state tracking.
- **Dynamic Autotrade Controls:** Operator commands (`/autotrade on`, `/autotrade off`, `/autotrade status`) enabling simulated paper entries on dynamic watchlist pairs while preserving intelligence collection.
- **Synthetic Short (SELL) Execution:** Full paper simulation of short selling with dedicated borrow, margin, and adverse fill modeling.
- **Cost-Adjusted Break-Even Precision:** Break-even logic advancing stop-loss to entry price plus round-trip exchange fees and spread buffers, eliminating commission-induced losses on break-even exits.
- **Dynamic Trailing Stops:** Automated trailing stop at $+0.75R$ once favorable excursion reaches $+1.5R$.
- **Shared API Coordinator & Cache:** SQLite WAL-mode cache and token-bucket rate limiter enforcing 600 weight/min ceiling with 30% position-safety reserve.
- **Windows Operational Scripts:** One-click batch launchers:
  - `INSTALL.bat`: Automated virtual environment creation and dependency resolution.
  - `START_SYSTEM.bat`: Controlled multi-console system supervisor.
  - `STOP_SYSTEM.bat`: Graceful stop signaling with zero lock corruption.
  - `SYSTEM_STATUS.bat`: Consolidated operational health telemetry.
- **Interactive Telegram UI:** Inline keyboards, reply menus, natural-language query resolution (`Analyze Bitcoin`, `Analyze ETH SOL`), and rich technical intelligence cards.
- **10 Standardized Timeframes:** Explicit `DATA_TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "1d", "1w", "1M"]` with monthly macro anchoring.

### Changed
- **Risk Budgeting Hardening:** Enforced 1.90% modeled target risk, 2.00% absolute risk ceiling, 0.10% safety buffer, and minimum Net RR $\ge 1.50$.
- **Global Concurrency Limit:** Enforced strict 1-position global portfolio limit across all monitored assets.
- **Telegram Notification Ownership:** Transferred trade execution alert ownership exclusively to the trading engine to prevent duplicate pushes.
- **Test Suite Modernization:** Comprehensive test suite expanded to 1,083 automated tests with a 100% pass rate (1,080 passed, 0 failed, 3 documented skips).

### Removed
- Obsolete PowerShell execution scripts from v1.0 (`run_bot.ps1`, `run_bot_forever.ps1`, `run_checks.ps1`, `run_tuner.ps1`, `run_validation.ps1`, `run_backtest.ps1`, `run_advanced_backtest.ps1`, `run_advanced_review.ps1`, `MIGRATE_FROM_COMPLETE.ps1`).

---

## [1.0.0] - 2026-11-20

### Added
- Baseline paper trading bot build with single-asset scanning.
- Core indicator engines (RSI, MACD, EMA, ATR, Bollinger Bands).
- Smart Money Concepts (BOS, CHoCH, FVG, Order Blocks, Liquidity Sweeps).
- Elliott Wave and Fibonacci retracement calculations.
- Basic paper trading simulation and trade journal.
