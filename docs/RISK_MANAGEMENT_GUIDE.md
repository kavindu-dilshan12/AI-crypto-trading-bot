# Risk Management & Position Sizing Guide
**System:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Version:** 2.0.0  
**Date:** 2026-11-27  

---

## 1. Capital Protection Philosophy

The V2.0 risk management architecture operates on a fail-closed, multi-tier protection model. All parameters are enforced at the code level and cannot be overridden by speculative market momentum or external signals.

---

## 2. Hardened Production Risk Invariants

| Invariant | Configured Value | Enforcement Module | Description |
|:---|:---:|:---|:---|
| **Virtual Paper Balance** | `10,000.00 USDT` | `config/settings.py` | Baseline starting simulated equity. |
| **Max Concurrent Positions** | `1 Position` | `PaperTradingEngine` | Strictly prevents multi-asset capital over-allocation. |
| **Modeled Risk Target** | `1.90% (190.00 USDT)` | `risk_management/sizing.py` | Target dollar loss per trade at stop loss. |
| **Absolute Risk Ceiling** | `2.00% (200.00 USDT)` | `execution/safety.py` | Hard mathematical cap on modeled trade risk. |
| **Safety Buffer** | `0.10% (10.00 USDT)` | `execution/safety.py` | Protective margin for adverse execution slippage. |
| **Min Net Risk-to-Reward** | `1.50 Net RR` | `risk_management/risk_reward.py`| Minimum acceptable return net of all fees. |
| **Exchange Fee Modeling** | `0.10% (10 bps)` | `paper_trading/engine.py` | Standard Binance spot VIP0 commission rate. |
| **Synthetic Bid-Ask Spread** | `5.0 bps (0.05%)` | `paper_trading/engine.py` | Modeled half-spread adverse execution. |
| **Execution Slippage** | `5.0 bps (0.05%)` | `paper_trading/engine.py` | Modeled market impact adverse execution. |

---

## 3. Position Sizing Formula

Position quantity is dynamically computed based on entry price, stop-loss distance, and modeled risk capital:

$$\text{Risk Distance} = |\text{Entry Reference Price} - \text{Stop Loss Price}|$$

$$\text{Adverse Execution Fraction} = \frac{\text{Spread BPS}}{20000} + \frac{\text{Slippage BPS}}{10000} = 0.00025 + 0.0005 = 0.00075$$

$$\text{All-in Unit Risk} = \text{Adverse Stop Distance} + \text{Entry Commission} + \text{Stop Commission}$$

$$\text{Position Size} = \min\left(\frac{\text{Balance} \times 0.0190}{\text{All-in Unit Risk}}, \frac{\text{Available Cash}}{\text{Entry Fill Price}}\right)$$

The computed size is then formatted to exchange `LOT_SIZE` step rules and checked against `MIN_NOTIONAL`.

---

## 4. Exit Rules & Dynamic Position Management

### 4.1 Partial Take-Profit (1.0R)
- When market price reaches 1.0R in profit, 50% of the position is automatically closed at adverse execution prices.
- Banked profit is locked into cash balance, reducing open risk immediately.

### 4.2 Cost-Adjusted Break-Even Stop (1.0R)
- Immediately upon partial TP execution, the stop-loss on the remaining 50% position is moved to a cost-adjusted break-even price:
  - **For BUY Trades:** $\text{BE Stop} = \text{Entry Price} + \text{Round-Trip Fees} + \text{Spread/Slippage Buffer} > \text{Entry Price}$
  - **For SELL Trades:** $\text{BE Stop} = \text{Entry Price} - \text{Round-Trip Fees} - \text{Spread/Slippage Buffer} < \text{Entry Price}$
- Ensures that under simulated execution, stopping out at break-even yields $Net\ Realized\ P\&L \ge 0.000000\ USDT$.

### 4.3 Trailing Stop Ratchet (1.5R Activation, 0.75R Distance)
- Activated once price advances to 1.5R.
- Trails behind highest price achieved at a fixed 0.75R distance, ratcheting strictly in the favorable direction (never moving backward).
