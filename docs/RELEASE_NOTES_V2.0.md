# Release Notes — V2.0.0
**Release Candidate:** AI Multi-Asset Trading Bot V2.0  
**Release Name:** `AI_MULTI_ASSET_TRADING_BOT_V2.0.zip`  
**Build Date:** 2026-11-27  
**Status:** **PASSED ALL RELEASE GATES (PRODUCTION STATUS: HOLD)**

---

## 1. Highlights & New Features

- **Multi-Coin Scanning Engine:** Upgraded from the legacy single-coin bot to an institutional-grade multi-asset scanner (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`).
- **Interactive Telegram Market Intelligence:** Natural language and slash command assistant (`Analyze BTC`, `/analyze ETH SOL`, `Monitor SOL`, `/watch DOGE`, `/watchlist`, `/signals`).
- **Persistent 50-Coin Watchlist:** SQLite-backed watchlist with capacity enforcement, multi-cycle confirmation states, and alert cooldowns.
- **S6.4.1–S6.4.9 Complete Engineering Hardening:** 10,000 USDT virtual capital, 1.90% modeled target risk, 2.00% ceiling, 0.10% safety buffer, 1 active position max, pre-entry Net RR validation ($\ge 1.50$), cost-adjusted break-even stops, coverage gap tracking, and cross-process exponential backoff.
- **Shared API Coordinator & Cache:** 600 weight/min ceiling, 30% reserve for position monitoring, fail-open lock contention (<250ms), and WAL-mode SQLite cache serving warm multi-timeframe candles in <2ms.
- **S6.5 Full System Validation:** 1,052 automated tests collected, 1,049 passed, 0 failed, 3 documented skips. All 17 market analysis methods verified across 6 market regimes.

---

## 2. Included Components

- Centralized configuration and safety rules (`config/settings.py`, `execution/safety.py`).
- Causal technical indicator calculations across 10 timeframes (`indicators/engine.py`).
- Advanced price-action analysis: BOS, CHoCH, Elliott Wave, Fibonacci, FVG, Liquidity (`bot/analysis.py`).
- Macro and fundamental intelligence layer (`fundamental/engine.py`, `fundamental/calendar.py`).
- Multi-asset candidate ranking and execution runner (`multi_coin/runner.py`, `run_multi_coin.py`).
- Interactive Telegram assistant and persistent watchlist (`multi_coin/interactive.py`, `multi_coin/watchlist.py`).
- Shared market data cache and rate limiter (`api/shared_cache.py`, `api/rate_limiter.py`).
- Trade journal and audit mirrors (`journal/trade_journal.py`, SQLite, CSV).
- Windows installation and execution scripts (`setup.bat`, `run_tests.bat`, `start_paper_bot.bat`, `start_telegram_assistant.bat`, `start_system.bat`).
- Complete documentation suite in `docs/` and portfolio evidence pack in `portfolio_evidence/linkedin/`.

---

## 3. Excluded Components (Security & Privacy Protection)

- Real `.env` credential files (only `.env.example` is distributed).
- Private Binance API keys and secret tokens.
- Private Telegram bot tokens and chat IDs.
- Active runtime databases (`*.sqlite`, `*.sqlite-wal`, `*.sqlite-shm`).
- Virtual environments (`.venv/`, `venv/`).
- Historical personal financial trading databases.
- Git revision metadata (`.git/`).
- Python bytecode and pytest caches (`__pycache__/`, `.pytest_cache/`).

---

## 4. Release Verdict

- **Offline Validation:** **GO / APPROVED**
- **Packaging Integrity:** **GO / APPROVED**
- **Live Integration:** **HOLD (Requires Operator Authorization)**
- **Supervised Pilot (S6.6):** **HOLD**
- **Real-Money Trading:** **STRICT HOLD / DISABLED**
