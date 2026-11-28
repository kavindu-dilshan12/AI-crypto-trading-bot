# S6.3 Multi-Coin PAPER + Telegram — Test Results (2026-11-22)

Source: user-uploaded `AI-Crypto-Trading-Bot-S6_3-WITH-ENV-AND-DATABASE-HOLD (1).zip`.

**Isolation:** All code changes and tests were performed on a separate extracted build. The uploaded ZIP was never modified. For the full legacy suite, byte-identical copies of the user's `data/` fixtures were temporarily placed in the isolated test build and checked against their ZIP originals. They are **not** shipped in the output ZIP.

## Automated tests

- `python -m pytest -q tests/test_multi_coin_paper_telegram.py`: **10 passed**.
- `python -m pytest -q` with isolated historical fixture copies: **922 passed, 2 failed**.
- The **two failures** are the known historical `trading_journal.db` SHA256 mismatch: test expects `08EFCB04744C3B4130DFB0A8744EDB3FF098D59B41FDB9A8504D2F7F6243CFBD`, uploaded fixture has `A95489EFD6166B5B69ACF2BD33F2A6AC3FE4C4A30B7FFCA79AC79D35D48D2A2C`. No baseline or database was altered.
- Syntax compilation: `python -m compileall -q .` passed.

## Coverage added

Watchlist validation; best eligible coin ranking; stale/HOLD/disabled SELL filtering; per-coin Binance lot/tick/min-notional constraints; R2 cost-aware sizing for PAPER BUY/SELL; PAPER position symbol persistence and closure; Telegram queue retry/dedupe; fail-safe fresh session/resume; mocked end-to-end multi-coin selection → pending retest → PAPER trade → close → Telegram messages.

## Unverified (do not claim complete)

Real Binance public API/network access, actual Telegram delivery, live multi-coin market-data rate limits, Windows process lock behavior, operator monitoring during power/network outages, coin-specific fundamental signal calibration, real-money readiness, and profitability. No live or real-money trading pilot was launched.

**Status:** Development/test build; further Windows integration testing and owner authorization are required before any new PAPER session. Live trading remains HOLD.
