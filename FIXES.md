# Final Build — Changes and Fixes

## Trade close / restart correctness

- Added persistent `last_market_check_time` and restart/network-gap reconciliation.
- Missing completed 1m Binance candles are replayed chronologically before the next live tick is trusted.
- Reconciliation applies partial TP, break-even, trailing-stop logic, final TP and SL.
- Ambiguous same-candle stop + profit touches resolve conservatively instead of assuming the profitable chronology.
- Reconciled exits preserve historical close time and settle the paper account immediately.

## Persistent signal lifecycle

- Added `data/signal_lifecycle.json` with atomic writes.
- Active signals keep immutable `signal_id`, original generated time, side, primary candle, reason and original confidence across restarts.
- Signals link to the paper trade ID.
- Traded signal fingerprints are consumed so the same primary setup cannot be reopened as a fresh trade after close.
- Legacy open positions are migrated into an active lifecycle record without resetting their original open time.

## Paper state / trade management

- Paper state schema upgraded while migrating older files.
- Open positions preserve remaining size, realized P&L, dynamic stop state, signal metadata and fundamental snapshot.
- Closed trades store close time, duration, balance after settlement and close reason.
- Existing partial TP / break-even / trailing management remains direction-aware for BUY and SELL.

## Complete history

- Extended SQLite journal with `trades`, `fundamental_snapshots`, `source_health`, `fundamental_events` and `fundamental_reactions` data.
- Added `python main.py --history [N]`.
- Added `python main.py --trade <id>` with merged SQLite + legacy position-management timeline.
- Dashboard shows the most recent settled trades.

## Fundamental / macro engine

Added `fundamental/` with:
- free/public CFTC COT positioning adapter (TFF + Disaggregated futures-only)
- unified official economic calendar from FRED/BLS/BEA/Federal Reserve
- ECB / BoE / BoJ / BoC central-bank schedule layer
- GDELT DOC 2.0 + Context 2.0 news adapter with URL deduplication
- Trading Economics optional calendar/consensus/actual adapter
- BLS public API context
- BEA national-accounts adapter
- official Federal Reserve monetary-policy RSS
- FRED rates/USD/liquidity context
- Cleveland Fed inflation-nowcast parser
- Atlanta Fed GDPNow parser for GDP pre-release context
- optional licensed CME FedWatch adapter (no website scraping)
- CoinMarketCal crypto events
- Financial Modeling Prep optional crypto + forex-news fallback
- event scoring, source-health handling and secret-safe HTTP errors
- release/reaction history at 5m, 15m, 1h, 4h and 24h

Fundamental source failures are isolated. Missing optional API keys do not crash paper mode.

### Refresh policy

- Economic calendar uses the normal cadence and can switch to a faster cadence around high-impact releases.
- Slow official/FRED context is cached for the configured slow-context interval.
- Crypto-news/event sources remain on the normal cadence even during fast event polling.
- Fundamental mode remains `OBSERVE` by default.

## Dashboard

Added clear separation between:
- process uptime
- persistent signal age
- persistent trade age
- current technical analysis
- advanced analysis
- fundamental/macro context
- source health / next event / countdown
- reconciliation state
- trade history/performance

## Future Forex / Gold foundation

Added `market_providers/` abstraction:
- Binance provider
- OANDA v20 provider
- provider factory

The current final BTC pipeline remains Binance by design. Forex/Gold activation is a later validation phase, not an automatic provider switch.

## Safety / limitations

- Fundamental pre-release estimates are probability/context models, not advance knowledge of unpublished official data.
- `PRE_EVENT_PAPER` is available only for paper experimentation and is not the default.
- Historical/reaction samples can be small and source APIs can be delayed/unavailable.
- Passing tests/backtests/validation gates does not guarantee future profitability.
