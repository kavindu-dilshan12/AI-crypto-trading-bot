# Known Limitations & Operating Boundaries
**System:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Version:** 2.0.0  
**Date:** 2026-11-27  

---

## 1. Algorithmic & Market Limitations

1. **Simulated Fills vs. Live Order Books:**
   - In PAPER simulation mode, execution prices are modeled assuming sufficient market liquidity at the calculated fill price (including 5 bps spread and 5 bps slippage).
   - In actual live markets during high-impact economic news (e.g. CPI, FOMC, NFP), thin liquidity can cause slippage exceeding modeled bounds.
2. **Break-Even Non-Negativity Guarantee Boundary:**
   - The non-negative net P&L guarantee at break-even stop-out is a **modeled mathematical guarantee** under normal order execution.
   - Flash crashes, market gaps, or exchange disconnections during live order routing can cause fills below the stop price in real trading.
3. **Discrete Sampling & Polling Latency:**
   - Because market data is polled discretely (every 5 seconds) rather than via microsecond tick feeds, intra-second flash spikes may be recorded with 1-minute OHLC extrema approximations.
4. **Fundamental Intelligence Strictly OBSERVE-Only:**
   - The fundamental intelligence layer (macro, FRED, COT, news) tracks market context and logs event sentiment, but is hard-coded to **OBSERVE-only**. It cannot execute or override technical trade decisions.
5. **No Automatic 50-Coin Execution:**
   - The automated trading runner is strictly limited to 3 coins (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`).
   - The 50-coin watchlist is for analysis, reporting, and monitoring alerts only.

---

## 2. Infrastructure & Operating Boundaries

1. **Binance IP Rate-Limiting:**
   - The system is configured for a global budget of 600 weight/minute.
   - If 50 watchlist coins are requested across all 10 timeframes on a completely cold cache ($50 \times 10 \times 2 = 1,000$ weight), adaptive batching requires approximately 2 minutes to warm the cache without exceeding IP limits.
2. **Hardware Power Loss:**
   - While SQLite Write-Ahead Logging (`WAL`) and atomic file replacement protect against process crashes, hardware power failure during an in-flight disk write could require file recovery from backup.
3. **Network Disconnections:**
   - If the host machine loses internet access, the bot cannot track live prices. Upon reconnecting, the reconciler backfills historical 1-minute candles and tags the unobserved interval as approximate.
