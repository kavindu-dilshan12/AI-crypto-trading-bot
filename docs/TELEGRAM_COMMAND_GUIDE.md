# Interactive Telegram Assistant & Command Guide
**System:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Version:** 2.0.0  
**Date:** 2026-11-27  

---

## 1. Overview

The V2.0 Interactive Telegram Assistant allows operators to query real-time technical analysis, inspect multi-timeframe confluence, manage a persistent 50-coin watchlist, and receive automated lifecycle alerts directly from Telegram.

> **GOVERNANCE POLICY:**  
> The automatic trading runner strictly scans `BTCUSDT`, `ETHUSDT`, and `SOLUSDT`.  
> User-requested coins via Telegram are for **analysis and monitoring only** and can **never** trigger autonomous trading execution.

---

## 2. Supported Commands & Natural Language Syntax

The assistant parser supports case-insensitive natural language queries and slash commands:

### 2.1 On-Demand Market Analysis
- `Analyze BTC` / `/analyze BTC` — Full technical analysis and multi-timeframe report for Bitcoin.
- `Analyze XRP` / `/analyze XRP` — Analyzes Ripple (auto-resolves common name to `XRPUSDT`).
- `Analyze ETH SOL BNB` / `/analyze ETH SOL BNB` — Batch analysis of up to 3 coins in parallel.
- `Analyze BTC/USDT` or `Analyze Bitcoin` — Normalizes trading pairs and asset names safely.
- `/report SYMBOL` — Generates a condensed technical and market structure summary.

### 2.2 Watchlist Management
- `Monitor SOL` / `/watch SOL` — Adds Solana to the personal persistent watchlist (up to 50 coins).
- `Stop monitoring XRP` / `/unwatch XRP` — Removes a coin from the persistent watchlist.
- `Show my watchlist` / `/watchlist` — Displays all currently monitored coins with their latest status and alert states.

### 2.3 System & Signal Status
- `Show latest signals` / `/signals` — Displays recent BUY, SELL, or HOLD signals and confidence scores.
- `/status` — Reports system health, active rate-limit budget, cache entries, and uptime.
- `/alerts` — Displays active entry confirmation and retest alerts.
- `/help` — Displays comprehensive command syntax and operational instructions.

---

## 3. Sample Interactive Telegram Output

```text
📊 BITCOIN (BTCUSDT) MARKET INTELLIGENCE
══════════════════════════════════════════════════
Signal:           BUY (Confidence: 82.5%)
Market Regime:    Strong Bullish Momentum
Multi-Timeframe:  Bullish (1h) | Bullish (4h) | Bullish (1d)
Current Price:    $96,450.00 USDT
24h Range:        $93,800.00 – $97,200.00

📐 TECHNICAL CONFLUENCE:
• RSI (14):       62.4 (Healthy Bullish Expansion)
• MACD:           Bullish Crossover (+48.20 Histogram)
• EMAs:           Aligned (Price > EMA20 > EMA50 > EMA100)
• Market Struct:  BOS Confirmed (Higher High at $96,800)
• Retest Zone:    $95,200.00 – $95,800.00

⚠️ RISK-MANAGED PARAMETERS (SIMULATED):
• Entry Zone:     $96,400.00 – $96,500.00
• Stop Loss:      $94,600.00 (-1.90% Risk)
• Take Profit:    $101,800.00 (+5.60% Reward, 2.95R)
• Modeled Net RR: 1.62 (Meets 1.50 Threshold)

💡 Status: WAITING_RETEST (Monitoring for healthy pullback)
══════════════════════════════════════════════════
```

---

## 4. Notification Types & Cooldowns

- **Retest Zone Reached:** Emitted once per cycle when price enters the confirmation retest zone.
- **Entry Confirmed:** Emitted when multi-cycle persistence is satisfied.
- **Invalidation Alert:** Emitted if price breaks through the invalidation bound ($0.75 \times \text{ATR}$).
- **Rate-Limit / Backoff Alert:** Emitted if Binance returns HTTP 429 or 418, detailing backoff seconds.
- **Deduplication:** Persistent outbox guarantees that duplicate messages are never sent across restarts.
