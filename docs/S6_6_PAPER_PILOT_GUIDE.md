# S6.6 Supervised PAPER Pilot Execution Guide
**System:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Phase Target:** S6.6 Extended Supervised Pilot  
**Date:** 2026-11-27  
**Status:** **PROCEDURAL GUIDE (PILOT EXECUTION IS PENDING OPERATOR AUTHORIZATION)**

---

## 1. Scope & Objective

The S6.6 Supervised Pilot is designed to evaluate real-time system performance, multi-asset scanner execution, network gap recovery, and interactive Telegram responsiveness under actual continuous market conditions.

> **STRICT SAFETY NOTICE:**  
> The S6.6 pilot is a **simulated PAPER pilot only**. No real funds are risked.  
> Do not start this pilot until explicit operator sign-off is granted following Phase 05 package verification.

---

## 2. Pre-Pilot Verification & Setup Checklist

1. **Operator Approval:** Verify written authorization to commence the S6.6 supervised pilot.
2. **Legacy Runtime Transition:**
   - Confirm legacy S6.4.1 PAPER bot (PIDs `9904`, `14720`) has been either archived or instructed to complete its current session.
   - If co-located on the same IP, verify that `BOT_SHARED_RATE_LIMIT=600` is active so legacy operations retain sufficient rate-limit headroom.
3. **Fresh Isolated Session Creation:**
   - Always initialize an independent session directory:
     ```cmd
     start_paper_bot.bat pilot_s6_6_session_01
     ```
   - Never point a new pilot run at historical session directories.
4. **Market Data Connectivity:** Verify that public Binance REST and WebSocket endpoints resolve cleanly without network proxy interference.
5. **Authorized Telegram Verification:**
   - Verify `BOT_TELEGRAM_TOKEN` and `BOT_TELEGRAM_AUTHORIZED_USERS` in `.env`.
   - Send `/status` to the bot to verify authorized two-way communication.

---

## 3. Pilot Operating Parameters

- **Virtual Capital:** Starting balance initialized strictly to `10,000.00 USDT`.
- **Trading Assets:** Automatic scanning active on `BTCUSDT`, `ETHUSDT`, `SOLUSDT`.
- **Position Limit:** Maximum 1 open position across all assets.
- **Risk Budget:** Modeled target risk 1.90% (190.00 USDT), absolute ceiling 2.00% (200.00 USDT).
- **Execution Friction:** 0.10% Binance spot fee, 5 bps spread, 5 bps slippage.
- **Break-Even Stop:** Cost-adjusted advancement at +1.0R.
- **Partial Take-Profit:** 50% position reduction at +1.0R.
- **Trailing Stop:** Activation at +1.5R with 0.75R distance.

---

## 4. Evidence Collection & Supervisory Procedures

During the pilot duration (recommended minimum 72 to 168 hours of continuous uptime):

### 4.1 Daily Supervisory Checks
- Review `/status` via Telegram at least twice daily.
- Inspect `paper_sessions/pilot_s6_6_session_01/paper_state.json` to verify balance and open position state.
- Check `paper_sessions/pilot_s6_6_session_01/trading_journal.db` for closed trade logs and timeline events.

### 4.2 Lifecycle Event Evidence
- Collect full execution evidence across:
  - At least one complete BUY trade lifecycle (entry, partial TP, break-even, trailing exit).
  - At least one complete synthetic SELL short lifecycle (if enabled).
  - At least one stop-loss closure (measuring modeled vs. realized gross and net P&L).
  - At least one offline or simulated network gap reconciliation.

### 4.3 Network & Gap Handling
- If host network disconnects occur, monitor the reconciler on reconnect:
  - Verify that missing 1-minute historical candles are fetched and replayed chronologically.
  - Verify that unobserved intervals are tagged with `BAR_EXTREMA_APPROXIMATE` or `TAINTED_UNVERIFIED_GAP` in trade statistics.

---

## 5. Final Pilot Audit & Release Decision

Upon completion of the scheduled pilot duration:
1. Generate complete trade statistics using `PaperTradingEngine.get_statistics()`.
2. Reconcile ending account balance:
   $$\text{Final Balance} = \text{Initial Balance} + \sum \text{Net Realized P\&L}$$
3. Audit coverage fidelity: verify that discrete sampled trades are clearly separated from approximate gap intervals.
4. Submit the verified S6.6 Pilot Audit Report to the operator for final production release sign-off.
