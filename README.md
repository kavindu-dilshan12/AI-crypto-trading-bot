# AI Crypto Trading Bot — Complete Paper Build

This build is a persistent BTCUSDT **paper-trading** bot. `main.py` does not place real Binance orders. Public Binance market data works without API keys; testnet credentials are optional and only used by separate execution-helper modules.

## The six requested upgrades

1. **Paper dashboard** — starting balance, realized balance, equity, realized/unrealized P&L, equity/realized ROI, original/remaining size, notional, R progress, management state, recent trades, profit factor, expectancy and max drawdown.
2. **Trade management** — default 50% partial TP at 1R, break-even at 1R, and one-way trailing stop from 1.5R with a 0.75R distance. BUY and SELL are direction-correct. Settings are centralized in `config/settings.py` and can be overridden by environment variables.
3. **Entry quality** — stable signal -> pending setup -> pullback/retest -> confirmation move -> completed 5m/15m alignment. The bot refuses excessive chase entries and cancels invalid/expired setups.
4. **No-lookahead backtest + tuner** — multi-timeframe snapshots only see candles that were fully closed at that historical decision time. Execution uses 5m bars when available, conservative stop-first same-bar handling, and the same partial/BE/trailing concepts. The tuner uses chronological 70% train / 30% validation and never auto-applies a weak sample.
5. **Journal/logging** — every analysis is recorded with signal/reason/action; OPEN, PARTIAL_TP, BREAK_EVEN, TRAILING_STOP and CLOSE events are recorded with price, size, P&L, balance and reason in SQLite + CSV.
6. **Long-run paper validation** — persistent position/pending state, active-runtime heartbeat, minimum trade count and performance gates. Passing the gates does not enable real-money trading.

## Windows quick start

Extract the ZIP to a new folder, for example:

```text
C:\Projech 02\AI-Crypto-Trading-Bot-complete
```

Then open PowerShell in that folder. You can reuse the existing virtual environment from the old project:

```powershell
cd "C:\Projech 02\AI-Crypto-Trading-Bot-complete"
& "C:\Projech 02\AI-Crypto-Trading-Bot\.venv\Scripts\Activate.ps1"
python -m pip install -r requirements.txt
.\run_checks.ps1
python main.py --once
```

If the diagnostic cycle is good:

```powershell
python main.py
```

For an optional supervisor that restarts only after an abnormal Python exit:

```powershell
.\run_bot_forever.ps1
```

`CTRL+C` stops a normal run safely. Paper position, pending state and journal are persisted.

## API keys

Paper mode uses public market data, so `.env` is not required. `.env` is intentionally not included in this package. Only if you intentionally use the separate Binance TESTNET execution helper, copy your existing `.env` into the project. Never paste API secrets into logs or chat.

## Backtest / tuning / validation

```powershell
python -m backtesting.engine --limit 50000
python -m backtesting.tuner --limit 50000
python -m validation.paper_validation
```

Or use the included PowerShell scripts:

```powershell
.\run_backtest.ps1
.\run_tuner.ps1
.\run_validation.ps1
```

The `--limit` value can also be controlled with `BOT_BACKTEST_LIMIT`.

The included latest database produced a no-lookahead historical run with 10 closed trades, +9.16% ROI, profit factor 2.19, and 4.27% max drawdown. This sample is **too small to establish profitability**. The chronological tuner explicitly returned `INSUFFICIENT_SAMPLE`: 8 train trades and 2 validation trades, with the validation slice negative. Therefore the observed tuner settings were not auto-applied.

For a materially larger historical sample, run the public-data backfill and then rerun backtest/tuning:

```powershell
python -m collector.history_backfill
python -m backtesting.engine --limit 50000
python -m backtesting.tuner --limit 50000
```

Backfill can take time and make many public Binance requests.

## Default management/validation settings

- Initial paper balance: 10,000 USDT
- Risk: 2% per planned trade
- Reward multiple: 2R
- Minimum decision confidence: 80%
- Stable signal cycles: 2
- Partial TP: 50% size at 1R
- Break-even: 1R
- Trailing: starts 1.5R, distance 0.75R
- Validation: >=30 closed trades and >=24 active hours, PF >=1.20, max DD <=10%, positive expectancy and positive realized ROI

These are configurable defaults, not guarantees or claims that they are optimal.

## State migration

The latest uploaded `data/paper_state.json` is included and migrated to the new schema. The existing open SELL trade is preserved rather than reset. Older compatible paper-state files are migrated automatically as well.

## Important strategy note

The bot uses multi-timeframe EMA/MACD/RSI/ADX/Bollinger logic. It is not the same script as TradingView RSI Divergence, so labels will not match 1:1. Correct code can still produce losing trades and hit stop loss. Backtests and paper validation reduce uncertainty; they cannot guarantee future profit.

## Advanced price-action / liquidity layer (new)

The bot now includes a **separate causal confluence engine** under `advanced_analysis/`:

- Confirmed swing market structure (HH/HL, LH/LL) and break-of-structure proxy.
- Liquidity maps from confirmed swing highs/lows, equal highs/lows, and wick-through/close-back liquidity sweep detection.
- ICT-style fair-value-gap detection using completed three-candle imbalances.
- Fibonacci retracement / value-zone confluence from confirmed swing legs.
- Elliott-style **wave-structure heuristic** from confirmed pivots. It is intentionally low-weight and is not presented as an exact Elliott Wave count.
- OHLCV order-flow / absorption proxy. This is explicitly **not a true footprint chart**: the existing historical DB does not contain price-level bid/ask aggressor volume. A real footprint module would need a separate live trade/order-flow collector and separate historical dataset.

### Safe rollout mode

The default is:

```text
BOT_ADVANCED_MODE=OBSERVE
```

In OBSERVE mode the advanced layer is displayed and journaled but **does not change entries or exits**. This is deliberate: it lets the current paper strategy continue unchanged while advanced signals are collected for comparison.

After enough data is collected, two optional modes are available:

```text
BOT_ADVANCED_MODE=GATE
BOT_ADVANCED_MODE=WEIGHT
```

`GATE` can only turn a base BUY/SELL into HOLD when strong advanced confluence points the other way; it can never force the opposite trade. `WEIGHT` makes only a small confidence adjustment and also never flips the side. Always backtest/paper-test a mode before using it.

Advanced observations are saved to:

```text
data/advanced_signals.csv
```

and advanced fields are also migrated into `data/trading_journal.db`.

Review collected observations with:

```powershell
.\run_advanced_review.ps1
```

This compares one observation per completed 1h candle with later 1h/4h closes and writes `data/advanced_review.json`. It is an observational diagnostic, not proof of profitability.

### About transient Binance DNS errors

A message such as `Failed to resolve 'api.binance.com'` is a DNS/network failure, not a strategy calculation failure. The live loop keeps the open paper state, does not manufacture a price from stale data, waits, and retries. This is safer than triggering stops/entries from a stale synthetic price.
