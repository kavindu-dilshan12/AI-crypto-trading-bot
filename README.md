# AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0

[![Release](https://img.shields.io/badge/release-v2.0.0-blue.svg)](https://github.com/kavindu-dilshan12/AI-crypto-trading-bot/releases)
[![Tests](https://img.shields.io/badge/tests-1080%20passed%2C%200%20failed%2C%203%20skipped-brightgreen.svg)](#test-suite--regression-results)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue.svg)](https://www.python.org/)
[![Database](https://img.shields.io/badge/sqlite-WAL%20mode-lightgrey.svg)](https://www.sqlite.org/)
[![Trading Mode](https://img.shields.io/badge/mode-PAPER%20SIMULATION%20ONLY-yellow.svg)](#disclaimer--operating-boundaries)
[![Real-Money Status](https://img.shields.io/badge/real--money%20trading-STRICTLY%20DISABLED-red.svg)](#disclaimer--operating-boundaries)

An institutional-grade, multi-process algorithmic trading framework and market intelligence suite engineered for cryptocurrency markets. Features mathematical risk budgeting, adverse-execution modeling, multi-timeframe price action analysis, cross-process rate-limiting, dynamic watchlist autotrading controls, and an interactive Telegram assistant.

---

## 1. Project Overview & Architecture

The **AI-Assisted Multi-Asset Algorithmic Trading System V2.0** is an enterprise-hardened Python trading engine decoupled into independent, resilient processes:

1. **Continuous Multi-Coin Paper Trading Engine (`run_multi_coin.py`):** Scans configured core assets and dynamic watchlists, computes multi-factor technical and price-action signals, enforces pre-trade mathematical risk gates, and simulates order executions with realistic fees, spreads, and slippage.
2. **Interactive Telegram Intelligence Assistant (`run_telegram_assistant.py`):** Provides a 24/7 operator interface with menu buttons, natural-language query resolution, persistent 50-pair watchlist management, and signal push notifications.
3. **Shared Market Cache & Token-Bucket Rate Limiter (`shared_market_data/`):** Coordinates API consumption across all processes using SQLite in WAL mode, ensuring Binance public API limits (1,200 weight/min) are never breached while serving warm candles in <2ms with 0 API weight.
4. **Local Windows System Controller (`system_control.py`):** Manages graceful startup, health verification, duplicate-process prevention, and safe shutdown across consoles.

![System Architecture](docs/images/02_System_Architecture.png)

---

## 2. V2.0 Key Features

- **Decoupled Process Concurrency:** The trading engine and Telegram assistant operate in isolated processes communicating via atomic file interfaces and SQLite WAL databases.
- **Dynamic 50-Asset Watchlist with Auto-Rotation:** Monitors up to 50 assets concurrently in rotating batches with FIFO eviction, persistent SQLite state, and alert cooldowns.
- **Dynamic Autotrade Controls:** Toggle automated paper entries on dynamic watchlist pairs on or off (`/autotrade on`, `/autotrade off`) while preserving market intelligence and alerting.
- **Synthetic SELL (Short) Execution:** Evaluates and simulates short positions with dedicated margin, borrow, and adverse-fill parameters in paper simulation mode.
- **Single Outbox Ownership:** Prevents duplicate Telegram messages through strict outbox ownership by the trading engine.
- **Comprehensive Windows Lifecycle Scripts:** One-click batch scripts for dependency setup (`INSTALL.bat`), system launch (`START_SYSTEM.bat`), graceful stopping (`STOP_SYSTEM.bat`), and real-time health inspection (`SYSTEM_STATUS.bat`).

---

## 3. 17 Market Analysis Methods

The decision engine evaluates **17 distinct analytical methods** to compute multi-factor confluence before generating directional signals:

| # | Analysis Method | Mathematical / Algorithmic Core | Timeframe Usage |
| :---: | :--- | :--- | :--- |
| **1** | **RSI (14)** | Relative Strength Index with Overbought (70) / Oversold (30) dynamic bounds | Primary (`1h`) |
| **2** | **MACD (12, 26, 9)** | Moving Average Convergence Divergence line, signal line, and histogram momentum | Primary (`1h`) |
| **3** | **EMA 20** | Exponential Moving Average for short-term dynamic support/resistance | Primary (`1h`) |
| **4** | **EMA 50** | Intermediate-term trend tracking filter | Primary (`1h`) |
| **5** | **EMA 100** | Medium-to-long term structural baseline | Primary (`1h`) |
| **6** | **EMA 200** | Macro trend bias filter (Bullish above, Bearish below) | Primary (`1h`) + Daily (`1d`) |
| **7** | **ATR (14)** | Average True Range for volatility calculation and dynamic stop placement | Primary (`1h`) |
| **8** | **Bollinger Bands** | 20-period SMA with $\pm 2\sigma$ standard deviation volatility envelopes | Primary (`1h`) |
| **9** | **Trend Scoring** | Multi-factor moving average alignment score (-100 to +100) | Multi-Timeframe |
| **10** | **Volume Ratio** | Relative volume vs. 20-period SMA volume baseline | Primary (`1h`) |
| **11** | **Market Structure (BOS)** | Break of Structure tracking higher highs / lower lows | Multi-Timeframe |
| **12** | **Change of Character (CHoCH)** | Early trend exhaustion and structural reversal detection | Multi-Timeframe |
| **13** | **Elliott Wave Modeling** | 5-wave impulse and 3-wave corrective cycle wave labeling | Multi-Timeframe |
| **14** | **Fibonacci Retracement** | Golden pocket levels (38.2%, 50.0%, 61.8%, 78.6%) | Multi-Timeframe |
| **15** | **Fair Value Gaps (FVG)** | 3-candle imbalance detection (bullish/bearish liquidity voids) | Primary (`1h`) + `4h` |
| **16** | **Liquidity Sweeps** | Identification of stop runs above swing highs and below swing lows | Primary (`1h`) + `4h` |
| **17** | **Order Flow Proxy** | Tick volume delta estimation and candle absorption analysis | Primary (`1h`) |

---

## 4. Configured Timeframes & Multi-Timeframe Confluence (MTF)

The system is configured for **10 standardized timeframes** in `config/settings.py` (`DATA_TIMEFRAMES`):

$$\text{Timeframes} = [1\text{m}, 5\text{m}, 15\text{m}, 30\text{m}, 1\text{h}, 2\text{h}, 4\text{h}, 1\text{d}, 1\text{w}, 1\text{M}]$$

- **Primary Execution Timeframe:** `1h` (All primary entry gates, candle close confirmation, and local risk metrics evaluate on `1h`).
- **Multi-Timeframe Confirmation (MTF):**
  - Fast Momentum: `15m`
  - Macro Trend & Liquidity: `4h`
  - Long-Term Bias: `1d`
  - Macroeconomic Regime: `1M` (Monthly HTF anchor prevents trading against macro cycles)

---

## 5. Risk Management Architecture

The risk engine enforces strict mathematical limits on every trade proposal:

- **1.90% Modeled Target Risk:** Capital allocated per trade is calculated to risk exactly 1.90% of total equity.
- **2.00% Risk Sizing Ceiling:** Hard cutoff preventing any position size from exceeding 2.00% risk under extreme volatility.
- **0.10% Risk Safety Buffer:** Added to stop distances to absorb market gaps and slippage.
- **Global 1-Position Limit:** Exactly one concurrent open trade is permitted across the entire portfolio.
- **Minimum Net Reward-to-Risk ($\ge 1.50$):** Every trade must offer a minimum net modeled RR of 1.50 *after* subtracting all fees, spread, and slippage.
- **Cost-Adjusted Break-Even & Trailing Stops:**
  - *Partial Take-Profit:* 50% closed at $+1.0R$.
  - *Break-Even Advance:* Stop moves to entry price plus round-trip exchange fees and spread buffers at $+1.0R$.
  - *Trailing Stop:* Automatically trails at $+0.75R$ once price reaches $+1.5R$.

![Risk Management Workflow](docs/images/06_Risk_Management_Workflow.png)

---

## 6. Shared API Coordination & Rate Limiting

To guarantee continuous compliance with Binance REST API quotas, the system implements a shared token-bucket rate limiter:

- **600 Weight/Minute Ceiling:** Conservative operational limit well below Binance's 1,200 weight/minute threshold.
- **30% Safety Reserve:** 30% of API capacity is strictly reserved for managing active open positions and trailing stops.
- **SQLite WAL Mode Caching:** Market data responses are cached locally in SQLite. Cached candles are served in $<2\text{ ms}$ with zero API weight consumed.
- **Fail-Open Concurrency:** Database lock contention resolves in $<250\text{ ms}$, ensuring uninterrupted execution loops.

![Watchlist and API Architecture](docs/images/09_Watchlist_and_API_Architecture.png)

---

## 7. Interactive Telegram Assistant

The Telegram assistant provides a secure, single-operator interface for monitoring and control:

![Telegram Interface](docs/images/08_Telegram_Interactive_Analysis.png)

### Supported Telegram Commands

| Command | Action |
| :--- | :--- |
| `/status` | Displays active session name, uptime, core universe, and health. |
| `/account` | Displays virtual balance, current equity, realized PnL, and ROI. |
| `/position` | Inspects active PAPER position details, current price, unrealized PnL, and stops. |
| `/watchlist` | Lists all 50 monitored pairs, latest signals, confidence, and alert states. |
| `/candidates` | Shows ranked directional candidates evaluated by the decision engine. |
| `/autotrade <on\|off\|status>` | Dynamically enables or disables paper execution on dynamic watchlist pairs. |
| `/pause <SYMBOL>` | Temporarily pauses paper trade entry for a specific symbol. |
| `/resume <SYMBOL>` | Resumes paper trade entry eligibility for a paused symbol. |
| `Analyze <SYMBOL(s)>` | On-demand multi-factor analysis (e.g. `Analyze BTC`, `Analyze ETH SOL ADA`). |

---

## 8. Installation & Operating Instructions

### Prerequisites

- Windows 10/11 or Windows Server (Powershell 5.1+ / CMD)
- Python 3.11, 3.12, or 3.13
- Git

### Setup

```cmd
:: 1. Clone repository
git clone https://github.com/kavindu-dilshan12/AI-crypto-trading-bot.git
cd AI-crypto-trading-bot

:: 2. Run automated installation (creates .venv and installs dependencies)
INSTALL.bat

:: 3. Configure credentials
copy .env.example .env
:: Edit .env to add your BOT_TELEGRAM_TOKEN and BOT_TELEGRAM_CHAT_ID
```

### Operation

```cmd
:: Launch complete system (starts trading engine and Telegram assistant)
START_SYSTEM.bat

:: Check live system status across all consoles
SYSTEM_STATUS.bat

:: Graceful shutdown (stops both consoles cleanly and releases locks)
STOP_SYSTEM.bat
```

---

## 9. Test Suite & Regression Results

The automated regression test suite rigorously verifies all strategy components, risk rules, and concurrency guards:

- **Total Tests Collected:** 1,083
- **Passed:** **1,080**
- **Failed:** **0**
- **Skipped:** **3** (integration tests requiring external live network access)
- **Pass Rate:** **100.0%** of runnable test suite

```cmd
:: Execute automated test suite
run_tests.bat
```

![Test Results](docs/images/05_Automated_Test_Results.png)

---

## 10. Known Limitations

1. **Simulated PAPER Execution Only:** The engine simulates fills, commissions, spreads, and slippage based on mathematical models. Real-money exchange order execution is strictly disabled.
2. **Single Global Position:** The engine enforces a strict 1-position concurrency limit. New signals are held or rejected until the active position exits.
3. **Public API Rate Limits:** Binance public REST endpoints are polled subject to rate limits. Multi-coin scanning cadences are throttled accordingly.
4. **Single-Chat Telegram Security:** The assistant strictly rejects commands from unauthorized users or group chats.

---

## 11. Disclaimer & Operating Boundaries

> [!WARNING]
> **SIMULATED PAPER TRADING ONLY — NOT FINANCIAL ADVICE**
> 
> This repository is for algorithmic research, backtesting, and simulated paper trading verification only. Real-money trading is **STRICTLY DISABLED** (`TRADING_MODE=PAPER`, `REAL_MONEY_TRADING=DISABLED`).
> 
> Past simulated performance, synthetic test suite results, and paper trading executions do not guarantee future live market results. No claim of proven profitability is made. Never trade with capital you cannot afford to lose.

---

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.
