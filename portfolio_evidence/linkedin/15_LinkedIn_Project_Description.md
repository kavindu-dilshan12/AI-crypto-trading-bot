# LinkedIn Featured Project Description

### Title:
**AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0**

### Organization:
Independent Engineering Project

### Dates:
November 2026 – Present

### Skills:
Python · Algorithmic Trading · Quantitative Risk Management · Concurrency & Multi-Processing · SQLite (WAL Mode) · API Rate Limiting · Telegram Bot API · Test-Driven Development (TDD) · System Architecture · Financial Engineering

---

### Description:

Engineered an institutional-grade, multi-asset cryptocurrency algorithmic trading, risk management, and interactive Telegram market intelligence system in Python.

Key Technical Highlights:
• **Preserved 17 Market Analysis Methods:** Built a causal, multi-timeframe analytical pipeline combining technical indicators (RSI, MACD, EMAs, ATR, Bollinger Bands), Market Structure (BOS, CHoCH), Elliott Wave, Fibonacci retracements, Fair Value Gaps (FVG), order flow proxies, and multi-cycle retest confirmation.
• **Hardened Risk Management (S6.4.1–S6.4.9):** Enforced a strict 10,000 USDT virtual capital base, modeled 1.90% target risk, 2.00% ceiling, 0.10% safety buffer, 1-position limit, and pre-entry Net Risk-to-Reward validation ($\ge 1.50$) modeling exchange fees, synthetic spread, and slippage.
• **Cost-Adjusted Break-Even Precision:** Architected a dynamic stop adjustment placing break-even stops at entry plus round-trip friction, guaranteeing non-negative net P&L upon stop-out under normal simulated fills.
• **Interactive Telegram Intelligence & 50-Coin Watchlist:** Created an interactive assistant supporting natural language and slash commands (`Analyze BTC`, `/analyze ETH SOL`, `Monitor SOL`, `/watch DOGE`, `/watchlist`, `/signals`) backed by a persistent SQLite watchlist and thread-safe deduplicated notification outbox.
• **Shared API Rate-Limit Coordinator & Market Cache:** Implemented a cross-process SQLite rate limiter capping traffic at 600 weight/min with a 30% reserve for position monitoring and lock contention fail-open (<250ms). A WAL-mode cache serves warm multi-timeframe candles in <2ms with 0 API weight consumption.
• **Rigorous Test-Driven Validation:** Achieved a 100% test pass rate across 1,083 automated regression tests (1,080 passed, 0 failed, 3 documented skips) covering end-to-end 22-step trade lifecycles, 50-coin load benchmarks, and dynamic autotrade safety arbitration.

*Operating Mode: Offline-validated PAPER trading prototype (Production Status: HOLD). Real-money trading strictly DISABLED. No claims of proven profitability.*
