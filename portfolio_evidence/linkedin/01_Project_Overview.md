# AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0
**Project Portfolio Overview & Engineering Summary**  
**Author:** Algorithmic Trading Systems Engineer  
**Date:** November 2026  
**Repository State:** Candidate V2.0 Release (100% Test Pass Rate)  
**Operating Mode:** PAPER Trading Simulation (Production Status: HOLD)

---

## 1. Project Background & Motivation

In quantitative cryptocurrency trading, many systems fail in live production not because of poor indicator formulas, but due to **infrastructure fragility**: exchange rate limits causing thread starvation, unverified assumptions about bid-ask spread and slippage, double-counting profits on partial exits, and unhandled network gaps.

This project upgraded an existing single-asset BTCUSDT paper-trading engine into an institutional-grade, multi-asset algorithmic trading and interactive Telegram intelligence framework (**V2.0**). The primary objective was to achieve mathematical risk rigor, process isolation, and cross-process cooperative API rate budgeting while preserving all 17 existing technical and market structure analysis methods.

---

## 2. Technical Stack & Architecture

- **Core Language:** Python 3.11–3.13 (pure standard library + pandas, numpy, requests, sqlite3, websockets).
- **Concurrency & State Management:** Multi-process architecture using SQLite in Write-Ahead Logging (`WAL`) mode with cooperative priority scheduling.
- **Exchange Integration:** Binance Spot Public Market Data API (REST + WebSocket listeners).
- **Messaging & Alerts:** Telegram Bot API via thread-safe persistent outbox with deduplication and exponential retry.
- **Risk Hardening (S6.4.1–S6.4.9):** Strict modeled risk targets (1.90%), absolute risk ceiling (2.00%), safety buffers (0.10%), 1-position max limit, pre-entry Net RR validation ($\ge 1.50$), cost-adjusted break-even stops, and coverage gap detection.
- **Verification:** 1,083 automated tests with 100% pass rate (1,080 passed, 0 failed, 3 documented skips).
- **Execution Governance:** Simulated tests vs actual PAPER trading distinction clearly enforced. Real-money trading strictly DISABLED. No claims of proven profitability.

---

## 3. Key Engineering Accomplishments

1. **Deterministic Multi-Asset Scanning:** Automatic scanning of 3 core assets (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`) under a strict 1-position exclusivity rule, preventing collateral over-allocation.
2. **Interactive Market Intelligence:** Natural language and slash-command Telegram assistant supporting up to 50 active Binance pairs for real-time analysis and monitoring.
3. **Shared API Rate-Limit Coordinator:** Inter-process rate limiter capping IP consumption at 600 weight/minute, reserving 30% capacity for critical position monitoring, and incorporating a 250ms fail-open timeout to eliminate thread starvation.
4. **Pre-Entry Net RR Validation:** Mathematical model evaluating adverse spread (5 bps), execution slippage (5 bps), and round-trip commissions (10 bps) before authorizing trade entry.
5. **Cost-Adjusted Break-Even Precision:** Places break-even stops at entry plus round-trip friction, guaranteeing non-negative net P&L upon stop-out under normal modeled fills.
6. **Subprocess Crash Recovery:** Atomic temp-file replacements and chronological offline candle reconciliation eliminate state corruption and duplicate trades across host restarts.
