# Release Manifest — AI Multi-Asset Trading Bot V2.0 Final Release

**Project Title:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Release Tag:** `v2.0.0-final`  
**Archive Target:** `AI_MULTI_ASSET_TRADING_BOT_V2.0_FINAL.zip`  
**Release Date:** 2026-11-27  
**Total Packaged Files:** 254 (including manifests)  
**Total Source Size:** 4.40 MB  
**Source Manifest SHA-256:** `e37fb6ead94a4f602a93256794ae70b85a7632fac8776bf02fd53bc6dda9b4ec`  
**Regression Test Status:** 1,083 collected | 1,080 passed | 0 failed | 3 skipped (100% pass)  

---

## 1. Directory Structure & File Counts

| Module / Directory | Staged File Count |
| :--- | :--- |
| `(root)` | 37 |
| `aI` | 1 |
| `advanced_analysis` | 9 |
| `api` | 5 |
| `backtesting` | 7 |
| `bot` | 3 |
| `collector` | 7 |
| `config` | 2 |
| `dashboard` | 1 |
| `decision_engine` | 2 |
| `docs` | 12 |
| `execution` | 6 |
| `fundamental` | 6 |
| `indicators` | 41 |
| `journal` | 2 |
| `lifecycle` | 4 |
| `market_analyzer` | 5 |
| `market_providers` | 5 |
| `multi_coin` | 6 |
| `paper_trading` | 1 |
| `portfolio_evidence` | 16 |
| `risk_management` | 6 |
| `strategy` | 6 |
| `tests` | 57 |
| `utils` | 1 |
| `validation` | 4 |
| `SOURCE_MANIFEST_SHA256.txt` | 1 |
| `RELEASE_MANIFEST.md` | 1 |

---

## 2. Security & Sanitization Exclusions

The following artifacts have been strictly audited and excluded from this package:
- **Zero Credentials:** No `.env`, private keys, Binance API secrets, or Telegram bot tokens.
- **Zero Active Databases:** No `*.sqlite`, `*.db`, or operational WAL files.
- **Zero Runtime Artifacts:** No `.venv`, `.pytest_cache`, `__pycache__`, or `.pyc` binaries.
- **Zero Ephemeral Logs / Locks:** No active session directories, lock files, or temporary stop requests.

---

## 3. Core Capabilities Packaged

1. **Market Analysis Engine:** 17 preserved deterministic and ML-assisted analysis techniques (RSI, MACD, EMA20/50/100/200, ATR, Bollinger Bands, BOS/CHoCH, Elliott Wave, FVG, Liquidity sweeps, Order Flow proxy, Confirmation & Retest).
2. **Hardened Risk Management:** S6.4.1–S6.4.9 full implementation (1.90% modeled target risk, 2.00% ceiling, 0.10% safety buffer, Net RR >= 1.50 pre-entry gate, Cost-Adjusted Break-Even non-negative P&L guarantee, strict 1-position limit).
3. **Interactive Telegram Assistant & Dynamic Autotrade:** Natural language and slash commands with dynamic `/autotrade on|off`, `/pause <SYM>`, `/resume <SYM>`, and single-sender notification ownership (`BOT_ENGINE_OWNS_OUTBOX=1`).
4. **Adaptive API & Cache Coordination:** SQLite-backed TTL cache and weighted token bucket rate limiter strictly enforcing the 600 weight/min ceiling with a 30% reserve for position monitoring.
5. **Windows Tooling Suite:** Complete Windows batch launcher suite (`INSTALL.bat`, `start_system.bat`, `STOP_SYSTEM.bat`, `SYSTEM_STATUS.bat`) with duplicate process prevention.
6. **Institutional Documentation & Portfolio Pack:** 15 refreshed LinkedIn portfolio assets, technical report PDF, carousel PDF, and architectural diagrams.
