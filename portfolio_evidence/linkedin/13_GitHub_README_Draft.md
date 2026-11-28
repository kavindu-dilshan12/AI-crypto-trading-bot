# GitHub README Draft — AI Multi-Asset Trading Bot V2.0

# AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0

[![Tests](https://img.shields.io/badge/tests-1080%20passed%2C%200%20failed-brightgreen.svg)](#testing)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue.svg)](https://www.python.org/)
[![Database](https://img.shields.io/badge/sqlite-WAL%20mode-lightgrey.svg)](https://www.sqlite.org/)
[![Status](https://img.shields.io/badge/status-PAPER%20simulation%20only-yellow.svg)](#operational-status)

An institutional-grade, multi-process algorithmic trading framework engineered for cryptocurrency markets. Features mathematical risk budgeting, adverse-execution modeling, multi-timeframe price action analysis, cross-process rate-limiting, dynamic watchlist autotrading controls, and an interactive Telegram market assistant.

---

## Key Highlights

- **17 Preserved Market Analysis Methods:** RSI, MACD, EMA20/50/100/200, ATR, Bollinger Bands, Trend Scoring, Volume Ratio, Market Structure (BOS/CHoCH), Elliott Wave, Fibonacci, Fair Value Gaps, Liquidity Sweeps, Order Flow Proxy, Confirmation & Retest Validation.
- **Strict Risk Governance (S6.4.1–S6.4.9):** Modeled 1.90% target risk, 2.00% ceiling, 0.10% buffer, max 1 active position, and pre-entry Net RR validation ($\ge 1.50$).
- **Cost-Adjusted Break-Even Precision:** Stops advance to entry plus round-trip exchange fees and adverse buffers, guaranteeing non-negative net P&L upon stop-out under normal modeled fills.
- **Shared API Coordinator & Cache:** 600 weight/min ceiling, 30% reserve for position monitoring, fail-open lock contention (<250ms), and WAL-mode SQLite cache serving warm candles in <2ms with 0 API weight.
- **Interactive Telegram Assistant & Dynamic Autotrade:** Natural language and slash commands (`Analyze BTC`, `/analyze ETH SOL`, `Monitor SOL`, `/watch DOGE`, `/autotrade on|off`, `/pause <SYM>`, `/resume <SYM>`).
- **Persistent 50-Coin Watchlist:** SQLite database enforcing 50-pair capacity with FIFO eviction, rotating background monitoring, alert cooldowns, and deduplicated notification outbox.
- **100% Automated Test Pass Rate:** 1,083 collected tests, 1,080 passed, 0 failed, 3 documented skips.
- **Clear Operational Distinction:** Automated tests measure synthetic scenarios; actual PAPER pilot runs in an isolated continuous session. Real-money trading is strictly disabled. No claims of proven profitability.

---

## Quick Start

```cmd
:: 1. Setup isolated virtual environment
setup.bat

:: 2. Run automated test suite
run_tests.bat

:: 3. Launch dry-run verification
start_system.bat --dry-run

:: 4. Start isolated PAPER trading session
start_paper_bot.bat pilot_01

:: 5. Start interactive Telegram assistant (in separate terminal)
start_telegram_assistant.bat
```

---

## License & Disclaimer

For research and simulated algorithmic paper trading only. Real-money trading is disabled by policy.
