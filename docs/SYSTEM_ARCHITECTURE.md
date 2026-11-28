# System Architecture & Technical Specifications
**System:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Version:** 2.0.0  
**Date:** 2026-11-27  
**Status:** **OFFLINE-VALIDATED PAPER TRADING PROTOTYPE (PRODUCTION STATUS: HOLD)**

---

## 1. Architectural Overview

The V2.0 system is an event-driven, multi-process algorithmic trading framework engineered for high reliability, deterministic execution, and strict risk preservation in volatile cryptocurrency markets.

```
┌────────────────────────────────────────────────────────────────────────┐
│                        OPERATOR & USER LAYER                           │
│     Telegram Client  /  CLI Terminals  /  Windows Batch Runners        │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────┐
│                      INTERACTIVE TELEGRAM ASSISTANT                    │
│   • Natural Language & Slash Command Parser (/analyze, /watch, etc.)   │
│   • 50-Coin Persistent SQLite Watchlist Store (Capacity & Cooldown)   │
│   • Thread-Safe Outbox Queue with Deduplication & Auto-Retry           │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────┐
│               SHARED INFRASTRUCTURE LAYER (Cross-Process)              │
│   • SharedRateLimitCoordinator: 600 weight/min ceiling, 6 priorities  │
│   • MarketDataCache: WAL-mode SQLite, TTL by timeframe, <2ms lookup    │
│   • Synchronized Backoff: Global HTTP 429/418 cooldown propagation     │
└──────────────────┬─────────────────────────────────┬───────────────────┘
                   │                                 │
┌──────────────────▼───────────────┐ ┌───────────────▼───────────────────┐
│     AUTOMATIC TRADING RUNNER     │ │      MARKET ANALYSIS PIPELINE     │
│       (BTCUSDT, ETHUSDT, SOLUSDT)│ │   (17 Preserved Analysis Methods) │
├──────────────────────────────────┤ ├───────────────────────────────────┤
│ • 1-Position Max Limit           │ │ • Technical Indicators (RSI, MACD)│
│ • Modeled 1.90% Target Risk      │ │ • Multi-Timeframe Confluence      │
│ • S6.4.2 Pre-Entry Net RR (1.50) │ │ • Market Structure (BOS, CHoCH)   │
│ • Cost-Adjusted Break-Even Stop  │ │ • Retest Validation & Sizing      │
│ • Trailing Stop & Partial TP     │ │ • Fundamental / Macro OBSERVE     │
│ • Crash Recovery & Reconciliation│ │ • AI/ML Predictive Models OBSERVE │
└──────────────────────────────────┘ └───────────────────────────────────┘
```

---

## 2. Core Subsystems & Components

### 2.1 Shared Rate-Limit Coordinator (`api/rate_limiter.py`)
- **Capacity:** Enforces a hard global ceiling of 600 weight/minute (50% of the Binance single-IP limit of 1,200), ensuring the co-located legacy S6.4.1 PAPER engine has abundant headroom.
- **Priority Tiers:**
  1. `POSITION_MONITORING` (Weight 1, 30% reserved capacity, 1.5s max age).
  2. `RECONCILIATION` (Weight 2, startup gap recovery).
  3. `TRADING_SCANNER` (Weight 2, 3-coin core scanner).
  4. `USER_ANALYSIS` (Weight 2, on-demand `/analyze` commands).
  5. `WATCHLIST_MONITORING` (Weight 2, background 50-coin monitoring).
  6. `NONESSENTIAL` (Weight 2, macro & statistics lookups).
- **Latency Protection:** Position monitoring acquires locks with a 250ms fail-open timeout, guaranteeing risk-management queries never freeze during database contention.

### 2.2 Shared Market Data Cache (`api/shared_cache.py`)
- **Storage:** SQLite configured with Write-Ahead Logging (`WAL`), `synchronous = NORMAL`, and `busy_timeout = 5000`.
- **Closed-Candle Immutability:** Historical closed candles are cached permanently; open candles have short TTLs (30s for 1m, 60s for 5m, etc.); live tickers have 1.5s TTL.
- **Pruning & Self-Healing:** Auto-prunes oldest records when capacity exceeds 2,000 entries. Catches `DatabaseError` and reinitializes automatically if file corruption occurs.

### 2.3 Market Analysis Pipeline (`bot/analysis.py`, `indicators/engine.py`)
- Preserves all 17 market analysis methods: Technical Indicators, Multi-Timeframe Confluence, Trend Scoring, Volume Momentum, Market Structure (BOS/CHoCH), Elliott Wave, Fibonacci, Fair Value Gaps, Liquidity Analysis, Order Flow Proxy, Fundamental Intelligence, AI/ML models, Confidence Scoring, Dual-Engine Consensus, Entry Confirmation, Retest Validation, and Decision Generation.
- Strict isolation: Supporting modules (FVG, Liquidity, Structure) act as confluence filters; Fundamental and AI/ML modules are strictly `OBSERVE`-only and cannot execute trades.

### 2.4 Risk Management & Execution (`risk_management/`, `execution/safety.py`)
- **Virtual Balance:** 10,000.00 USDT virtual paper capital.
- **Risk Budget:** Target risk 1.90% (190.00 USDT), absolute ceiling 2.00% (200.00 USDT), safety buffer 0.10% (10.00 USDT).
- **Pre-Entry Net RR (S6.4.2):** Models 0.10% spot fees, 5 bps spread, 5 bps slippage, and 50% partial TP runner distance; requires effective Net RR $\ge 1.50$.
- **Cost-Adjusted Break-Even (S6.4.3):** Stop is advanced to entry plus round-trip commissions and execution buffers upon hitting 1.0R, ensuring non-negative net P&L upon stop-out under normal modeled fills.

### 2.5 Interactive Telegram Assistant (`multi_coin/interactive.py`, `multi_coin/watchlist.py`)
- **Command Parser:** Flexible regex and natural language recognition (`Analyze BTC`, `/analyze ETH SOL`, `Monitor SOL`, `/watch DOGE`, `/watchlist`, `/signals`).
- **50-Coin Watchlist:** Persistent SQLite store enforcing 50-pair capacity with FIFO eviction, multi-cycle confirmation tracking, and alert cooldowns.
- **Outbox System:** Thread-safe outbox buffers alerts during Telegram API outages and flushes with deduplication upon reconnection.

---

## 3. Data Integrity & Crash Recovery

1. **Atomic State File Replacement:** The primary account state (`paper_state.json`) is updated atomically via temp-file replacement (`temp.replace(self.state_file)`), preventing partial-write corruption.
2. **Journal Mirrors:** SQLite `trading_journal.db` and CSV files act as append-only mirrors. If a journal write fails, primary state remains intact.
3. **Reconciliation on Restart:** Reconciles missing 1-minute historical candles chronologically after an offline gap, evaluating SL/TP conservatively without look-ahead bias.
