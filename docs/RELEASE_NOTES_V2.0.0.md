# AI Multi-Asset Trading Bot V2.0.0 — Release Notes

**Release Date:** 2026-11-28  
**Release Tag:** `v2.0.0`  
**License:** MIT  
**Operating Posture:** Supervised PAPER Simulation Only (`REAL_MONEY_TRADING=DISABLED`)

---

## Highlights

The **V2.0.0 Final Safety Release** marks a major architectural evolution from the single-asset baseline into an institutional-grade, multi-process algorithmic trading system.

### Core Enhancements

1. **Multi-Process Architecture:** Independent execution consoles for the paper trading engine (`run_multi_coin.py`) and the Telegram assistant (`run_telegram_assistant.py`), coupled via atomic status files and SQLite WAL databases.
2. **Persistent 50-Coin Watchlist:** Tracks up to 50 user-requested crypto assets with FIFO rotation, alert cooldowns, and on-demand operator analysis.
3. **Dynamic Autotrade Controls:** Operator commands `/autotrade on` and `/autotrade off` allow automated paper trading entries on dynamic watchlist pairs while preserving intelligence collection.
4. **Mathematical Risk Budgeting:**
   - 1.90% modeled target risk
   - 2.00% risk sizing ceiling
   - Minimum Net RR $\ge 1.50$ pre-entry validation
   - Global 1-position concurrency limit
5. **Cost-Adjusted Break-Even & Trailing Stops:** Advances stop-loss to entry plus round-trip exchange fees and spread buffers, eliminating commission-induced losses on break-even exits.
6. **Shared API Rate Limiter & Cache:** Enforces a 600 weight/min ceiling with a 30% position safety reserve, serving warm candles from local SQLite cache in $<2\text{ ms}$ with 0 API weight.
7. **Production Verification:** Full automated regression suite verified at **1,080 passed, 0 failed, 3 skipped** (100% pass rate).

---

## Verification Artifacts & Checksums

- **Final Release ZIP:** `AI_MULTI_ASSET_TRADING_BOT_V2.0_FINAL.zip`
- **SHA-256 Checksum:** `29ad38bb8c6f4e09cca33297d2b3378774052ba3927bef242a187b4b24593a4d`
- **File Size:** `2,663,991 bytes`

---

## Operational Boundary & Disclaimer

This software is strictly for educational research, algorithmic backtesting, and simulated paper trading. Real-money exchange order execution is physically and logically disabled in code (`TRADING_MODE=PAPER`, `REAL_MONEY_TRADING=DISABLED`). Past simulated performance does not guarantee future results.
