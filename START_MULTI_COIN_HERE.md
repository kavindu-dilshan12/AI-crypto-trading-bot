# S6.3 Multi-Coin PAPER + Telegram — Setup & Safety

**Build:** 2026-11-22 | **Status:** source/test build, **NOT real-money approved** | **Live exchange orders:** NONE.

This ZIP is an upgraded **source-only** copy of the user's S6.3 project. The original BTC `main.py` runner, strategy/advanced/fundamental modules, and legacy tests are retained. A **separate** `run_multi_coin.py` entry point uses the **same original S6.3 decision pipeline** on each coin, ranks valid signals, then runs the existing PAPER engine. It does **not** implement real Binance orders. You may independently place **manual** Binance trades, but do not treat an unvalidated signal as guaranteed or as an authorization to risk real funds.

## What is included

- Configurable **1–8 Binance USDT pairs** (no hidden hardcoded final watchlist). Independent **closed-candle** analysis for each pair using original technical, advanced, strategy and decision logic. Original macro/fundamental data is reused as **OBSERVE ONLY**, not a per-coin confirmation gate.
- Transparent candidate ranking: **confirmed directional signal**, **fresh 1h candles**, **original confidence** descending, absolute market score descending, symbol alphabetical as a tie-break. Only candidates passing original confidence, R2 risk, exchange quantity/price/notional filters can be selected. **No eligible signal = no trade**. Scores are **not** calibrated across coins and the ranking is a heuristic, not proof of profitability.
- **Original entry discipline:** required stable analysis cycles, pullback/retest, lower-timeframe alignment, chase/invalidation checks. A confirmed signal alert means **PENDING entry**, not a guaranteed open trade.
- **One PAPER position at a time.** BUY → simulated LONG. SELL → simulated SHORT only when BOTH the explicit `--paper-short` flag and session `BOT_ALLOW_SYNTHETIC_SELL=true` are supplied. Otherwise SELL is observed but cannot open a PAPER short.
- Symbol-specific PAPER state, exchange lot/tick/min-notional checks, existing R2 modeled all-in stop-loss risk **≤2%**, simulated 1x collateral, 0.1% fee / 5 bps spread / 5 bps slippage defaults for the new runner (overridable in the session environment). Actual gaps and fills can exceed modeled losses.
- Existing PAPER SL, TP, partial TP, break-even, trailing, realized/unrealized P&L and offline candle reconciliation; price monitoring uses the **open position's symbol**, not always BTC.
- Telegram: pending signal, PAPER open, management events, periodic open P&L/SL/TP, close/final P&L, restart and monitoring errors. Persistent retry outbox with duplicate keys. Telegram is **at-least-once**, so a crash can cause a duplicate message.
- Isolated session directory, single-process OS lock, explicit resume, durable state and journal recovery. No existing canonical `data/` or historical `data_pilot/` files included or overwritten.

## 1. Install (Windows PowerShell)

Extract the ZIP to a **NEW** folder. Do not overwrite your original project or its `data/` directory.

```powershell
cd "C:\PATH\TO\S6_3_MULTI_COIN_PAPER_TELEGRAM"
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q tests\test_multi_coin_paper_telegram.py
```

If `py -3.13` is not installed, use your available Python 3.11+ interpreter. A new `.venv` is required; Windows binaries from the original ZIP are intentionally not included.

## 2. Configure Telegram **privately**

Create a Telegram bot with BotFather, start a chat with it, and obtain the intended chat ID. Never post your bot token/chat ID in a chat, screenshot, public Git repository, or support ticket.

Set the values **in your own PowerShell session** (replace placeholders locally; do not send them to anyone):

```powershell
$env:BOT_TELEGRAM_TOKEN = "<your-private-bot-token>"
$env:BOT_TELEGRAM_CHAT_ID = "<your-private-chat-id>"
```

The ZIP has no `.env` and does not need Binance trading API keys. Telegram can be explicitly disabled for local tests with `--no-telegram`. Do not use that flag if you expect notifications.

## 3. Read-only scan (NO PAPER trades)

```powershell
.\.venv\Scripts\python.exe run_multi_coin.py --scan-once --symbols BTCUSDT,ETHUSDT,SOLUSDT
```

This downloads public candles and reports original S6.3 signal/confidence. It does **not** open PAPER trades or place real orders. Fundamental refresh is omitted in this quick diagnostic; the continuous PAPER runner uses the existing macro/fundamental OBSERVE engine.

## 4. PAPER-only monitor — **requires separate owner approval**

**Do not start a new pilot or continuous PAPER run merely because this ZIP exists.** First confirm power/network availability, Telegram delivery, original/historical backups, watchlist and isolated path, and whether someone can supervise open positions.

After **separate explicit owner authorization**, an example **LONG-only** PAPER session is:

```powershell
.\.venv\Scripts\python.exe run_multi_coin.py --paper --symbols BTCUSDT,ETHUSDT,SOLUSDT --data-dir ".\paper_sessions\session_001"
```

For **PAPER LONG + synthetic SHORT** only, and **only if separately approved**, in the same PowerShell session:

```powershell
$env:BOT_ALLOW_SYNTHETIC_SELL = "true"
.\.venv\Scripts\python.exe run_multi_coin.py --paper --paper-short --symbols BTCUSDT,ETHUSDT,SOLUSDT --data-dir ".\paper_sessions\session_002"
Remove-Item Env:BOT_ALLOW_SYNTHETIC_SELL -ErrorAction SilentlyContinue
```

The two opt-ins are mandatory. Without them, SHORT is **OFF**. Never change the original `.env` to enable SHORT permanently. The watchlist above is **an example**, not an owner-approved final coin list. Choose coins explicitly after review.

The monitor runs continuously until manually stopped. It has **no arbitrary 120/300-minute cutoff**; the original `main.py --pilot` still has its separate supervised pilot controls. **Do not leave the computer unattended with an open PAPER position**: all SL/TP logic is local and stops when the process/PC is offline. Telegram alerts require internet access and successful delivery.

## 5. Resume the **same** PAPER session after a restart

```powershell
.\.venv\Scripts\python.exe run_multi_coin.py --paper --resume --symbols BTCUSDT,ETHUSDT,SOLUSDT --data-dir ".\paper_sessions\session_001"
```

If the original session used `--paper-short`, the resumed session must use it **and** the same explicit environment opt-in. Do not change the watchlist, switch a LONG-only session into SHORT mode, or reuse a session folder for a new test. The monitor uses the saved position symbol and checks offline gaps before processing fresh prices. A gap can remain uncertain; Telegram does not create a remote protective order.

## 6. Logs and status

Within the **new** session directory only:

- `multi_status.json` — watchlist, candidates, PAPER position, account equity, P&L and alert queue count.
- `paper_state.json` — authoritative PAPER account/trade history.
- `trading_journal.db`, `signals.csv`, `trades.csv` — journal/mirrors.
- `signal_lifecycle.json`, `multi_runtime.json` — durable signal and pending-entry state.
- `telegram_outbox.json` — queued/delivered alert keys and text (NO tokens).
- `pilot_session.lock` — single-monitor protection.

If an error reports journal recovery failure, **stop and investigate** rather than deleting state/locks. Do not copy these session files into canonical `data/`.

## 7. Validation status and limitations

- Offline unit/regression suite on this delivered source: **922 passed, 2 failed**. The 2 failures are **pre-existing historical journal SHA256 assertions** expecting `08EFCB...` while the uploaded historical database has `A95489...`. The file was **not repaired or rebased**.
- **10 new network-free multi-coin/PAPER/Telegram tests passed**. They exercise symbol selection, risk/sizing, both PAPER directions, entry/close, Telegram retry/deduplication and session isolation.
- **NOT verified here:** real Binance public-data access, Telegram Bot API delivery, Windows power/lock behavior, 24/7 operation, end-to-end live market forward performance, coin-specific fundamental validity, real exchange order execution (deliberately absent), or strategy profitability.
- Binance symbol filters are checked through public market metadata; missing metadata or stale candles block new entries.
- Fundamental analysis remains macro/BTC-oriented and OBSERVE-only. No invented altcoin-specific fundamental score is used.
- Signal confirmation is not a prediction guarantee; model confidence is not a calibrated probability of winning.
- This build is **PAPER validation only**, **not certified for real-money trading**. Real-money execution remains the owner's separate manual Binance decision.

## 8. Preserve originals

Keep the original S6.3 folder, `.env`, canonical `data/`, historical `data_pilot/`, original journal and backups unchanged. The source-only ZIP deliberately excludes all of them, as well as `.venv`, Git internals, test caches and machine-specific paths.
