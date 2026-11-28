# Fundamental / Macro Setup

This build adds a structured fundamental layer to the BTCUSDT paper bot. The default mode is **OBSERVE**, so fundamental data is displayed and journaled without changing entries. Do not treat a pre-release estimate as the unreleased official value: the bot builds a probability/bias from public information and then updates again when the published actual becomes available.

## Data-source hierarchy

The bot deliberately separates calendar/consensus, official releases, macro context, and crypto-specific news instead of trusting one website for everything.

| Purpose | Provider used by this build | Notes |
|---|---|---|
| Unified economic calendar | FRED release dates + BLS + BEA + Federal Reserve | Free/official sources; exact release times are preserved where the source provides them. |
| Global central-bank calendar | ECB + Bank of England + Bank of Japan + Bank of Canada | Official schedules; date-only meetings never trigger the minute-level event guard. |
| Institutional positioning | CFTC Commitments of Traders | Public CFTC Socrata API; no paid key. TFF is used for financial futures/BTC/FX and Disaggregated for Gold. |
| Live news context | GDELT DOC 2.0 + Context 2.0 | Free/no API key. Queries are deduplicated and refreshed on the configured interval. |
| Crypto market sentiment | Alternative.me Crypto Fear & Greed Index | Free/no API key. Displayed as observation-only context; never treated as a standalone trade signal. |
| Official US labor/inflation context | U.S. BLS | Public API works without a registration key; a registered key can increase limits. |
| Official US GDP/PCE/national-accounts context | U.S. BEA | API key required for this adapter. |
| FOMC/monetary-policy releases | Federal Reserve | Official public RSS/calendar; no key. |
| Yields, real yields, USD, Fed assets, TGA, RRP, WTI | FRED | API key required. |
| CPI/PCE pre-release nowcast | Cleveland Fed Inflation Nowcasting | Public page; parser failure is non-fatal. |
| GDP pre-release nowcast | Atlanta Fed GDPNow | Public model nowcast; parser failure is non-fatal. |
| Fed decision probabilities | CME FedWatch | Optional licensed API only; the bot does not scrape the website. |
| Crypto event calendar | CoinMarketCal | Optional API key. |
| Premium crypto/forex news fallback | Financial Modeling Prep | Optional. The Basic/free plan can return HTTP 402 for news endpoints; the bot now redacts API keys from such errors. |

Useful source pages:
- Trading Economics API: https://tradingeconomics.com/api/
- BLS Developers: https://www.bls.gov/developers/
- BEA API: https://apps.bea.gov/api/
- Federal Reserve monetary policy: https://www.federalreserve.gov/monetarypolicy.htm
- FRED API: https://fred.stlouisfed.org/docs/api/fred/
- Cleveland Fed Inflation Nowcasting: https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting
- Atlanta Fed GDPNow: https://www.atlantafed.org/research-and-data/data/gdpnow
- CME FedWatch: https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html
- CoinMarketCal API: https://coinmarketcal.com/en/api
- Financial Modeling Prep docs: https://site.financialmodelingprep.com/developer/docs

## Free Phase-1 providers now wired into the bot

The uploaded final build now reads these three free/public layers directly:

1. **CFTC COT** — weekly institutional positioning.
2. **Unified Economic Calendar** — FRED/BLS/BEA/Fed plus ECB/BoE/BoJ/BoC schedules.
3. **GDELT News** — broad and context-level current news.
4. **Crypto Fear & Greed** — public daily sentiment index, captured as context only. It does not add BUY/SELL score or alter execution.

Add/keep this block in `.env`:

```env
CFTC_COT_ENABLED=True
CFTC_COT_API_BASE=https://publicreporting.cftc.gov/resource
CFTC_COT_APP_TOKEN=
CFTC_COT_TFF_FUTURES_ONLY_DATASET=gpe5-46if
CFTC_COT_TFF_COMBINED_DATASET=yw9f-hn96
CFTC_COT_DISAGG_FUTURES_ONLY_DATASET=72hh-3qpy
CFTC_COT_DISAGG_COMBINED_DATASET=kh3c-gbw2
CFTC_COT_LOOKBACK_WEEKS=156
CFTC_COT_MARKETS=BTC=BITCOIN|GOLD=GOLD|EUR=EURO FX|JPY=JAPANESE YEN|GBP=BRITISH POUND|DXY=U.S. DOLLAR INDEX

ECONOMIC_CALENDAR_ENABLED=True
ECONOMIC_CALENDAR_FRED=True
ECONOMIC_CALENDAR_BLS=True
ECONOMIC_CALENDAR_BEA=True
ECONOMIC_CALENDAR_FED=True
ECONOMIC_CALENDAR_ECB=True
ECONOMIC_CALENDAR_BOE=True
ECONOMIC_CALENDAR_BOJ=True
ECONOMIC_CALENDAR_BOC=True
ECONOMIC_CALENDAR_DAYS_AHEAD=14

GDELT_NEWS_ENABLED=True
CRYPTO_FEAR_GREED_ENABLED=True
GDELT_DOC_API_BASE=https://api.gdeltproject.org/api/v2/doc/doc
GDELT_CONTEXT_API_BASE=https://api.gdeltproject.org/api/v2/context/context
GDELT_TIMESPAN=24h
GDELT_MAX_RECORDS=75
GDELT_REFRESH_MINUTES=15
GDELT_QUERIES=BTC:("bitcoin" OR "btc" OR "cryptocurrency" OR "crypto");MACRO:("Federal Reserve" OR FOMC OR CPI OR inflation OR payrolls OR "nonfarm payrolls" OR Treasury OR yields);FXGOLD:(dollar OR euro OR yen OR pound OR forex OR gold OR bullion)
```

CFTC COT is treated as **weekly positioning context**, not as a standalone trade signal. GDELT news is deduplicated and fed into the existing bounded news-risk layer. Official calendar events with only a date (rather than an exact release time) are shown for planning but do not activate the minute-level event guard.

## Put credentials in your local `.env`

The sanitized handoff ZIP ships `.env.example` with blank placeholders. Copy it to `.env`, fill only the credentials you use locally, and never commit `.env` to GitHub.

Add only the keys you actually use:

```env
# Existing optional Binance TESTNET credentials. Public BTC paper data does not require these.
BINANCE_API_KEY=
BINANCE_SECRET_KEY=

# Fundamental providers
TRADING_ECONOMICS_API_KEY=
FRED_API_KEY=
BLS_REGISTRATION_KEY=
# BLS_API_KEY= is still accepted as a backwards-compatible alias.
BEA_API_KEY=
COINMARKETCAL_API_KEY=
FMP_API_KEY=

# Optional licensed CME FedWatch API supplied by your subscription
CME_FEDWATCH_API_URL=
CME_FEDWATCH_API_TOKEN=

# Fundamental behaviour
BOT_FUNDAMENTAL_ENABLED=true
BOT_FUNDAMENTAL_MODE=OBSERVE
BOT_FUNDAMENTAL_REFRESH_SECONDS=60
BOT_FUNDAMENTAL_FAST_REFRESH_SECONDS=15
BOT_FUNDAMENTAL_FAST_WINDOW_MINUTES=20
BOT_FUNDAMENTAL_SLOW_CONTEXT_SECONDS=1800
BOT_FUNDAMENTAL_EVENT_LOOKAHEAD_HOURS=48
BOT_FUNDAMENTAL_EVENT_GUARD_MINUTES=30
BOT_FUNDAMENTAL_EVENT_COOLDOWN_MINUTES=10
BOT_FUNDAMENTAL_BLOCK_OPPOSITE_CONFIDENCE=70
BOT_FUNDAMENTAL_CONFIRM_BONUS_MAX=10
BOT_FUNDAMENTAL_PRE_EVENT_MIN_CONFIDENCE=80
BOT_CLEVELAND_NOWCAST_ENABLED=true
BOT_ATLANTA_GDPNOW_ENABLED=true
```

Missing optional keys do not stop paper mode. The dashboard marks those sources as `NOT CONFIGURED` and the engine degrades to the sources that are available.

## Modes

`OBSERVE` is the safe default. It calculates, displays, caches, and journals the fundamental view but does not modify a technical entry.

`GATE` can block a technical entry when the fundamental layer is strongly opposite, and it can activate a high-impact event guard. `WEIGHT` can add only a bounded confidence bonus when fundamental and technical direction agree, while still blocking strong conflicts. `PRE_EVENT_PAPER` may promote a HOLD into a paper-only pre-event direction when the upcoming high-impact event has sufficiently high fundamental confidence and the technical/advanced layers are not opposite.

Do not enable `PRE_EVENT_PAPER` merely because the code supports it. Collect OBSERVE-mode event/reaction history first and evaluate it on paper data.

## Refresh behaviour

The economic calendar is the fast path. Normally it refreshes every 60 seconds. Within the configured fast window around a high-impact release it can refresh every 15 seconds. Slow-moving BLS/BEA/Fed/FRED/Cleveland context is cached for 30 minutes, and crypto-news/event providers stay on the normal cadence. This prevents the fast event loop from repeatedly hammering slow upstream APIs.

## Test provider health

From the project root:

```powershell
python fundamental_check.py
```

or:

```powershell
.\run_fundamental_check.ps1
```

No API-key values are printed, and the command never opens a trade.

## Provider Health & Data Freshness Monitoring (Phase 1)

The system includes a centralized provider health and data freshness monitor (`fundamental/health.py`) that audits each data source on every refresh cycle.

### Status Definitions

| Status | Meaning |
|---|---|
| `HEALTHY` | Provider request succeeded, response passed schema validation, and data timestamp is within category freshness SLA. |
| `DEGRADED` | Provider partially succeeded (e.g. some series failed, retry succeeded after failure), or valid cached fallback is currently served after transient error. |
| `STALE` | Provider succeeded previously, but data age has exceeded the expected update SLA for its category. |
| `FAILED` | Provider request failed (HTTP error, connection reset, timeout, schema violation) and no fresh fallback is available. |
| `NOT_CONFIGURED` | Provider is enabled but required API credentials or URLs are missing. |
| `DISABLED` | Provider is explicitly deactivated via environment configuration. |

### Category Freshness SLAs

| Category | Default Freshness Threshold | Sources |
|---|---|---|
| `NEWS` | 2 hours (7,200s) | GDELT DOC/Context 2.0, FMP |
| `SENTIMENT` | 36 hours (129,600s) | Alternative.me Crypto Fear & Greed |
| `CALENDAR` | 48 hours (172,800s) | Unified Economic Calendar, Trading Economics |
| `POSITIONING` | 10 days (864,000s) | CFTC COT (weekly release) |
| `NOWCAST` | 7 days (604,800s) | Cleveland Fed Inflation Nowcast, Atlanta Fed GDPNow |
| `MACRO_RATES` | 7 days (604,800s) | FRED |
| `MACRO_LABOR` | 45 days (3,888,000s) | BLS (monthly releases) |
| `MACRO_GROWTH` | 90 days (7,776,000s) | BEA (quarterly/monthly releases) |
| `MONETARY_POLICY` | 14 days (1,209,600s) | Federal Reserve RSS, CME FedWatch |
| `CRYPTO_EVENTS` | 48 hours (172,800s) | CoinMarketCal |

### Security & Error Isolation

- **Secret Redaction:** `sanitize_error()` automatically strips API keys, tokens, bearer headers, and credential query parameters before logging.
- **Error Isolation:** Individual provider failures are contained in thread pools; an outage in one optional source never crashes the trading bot.
- **Thread Safety:** `FundamentalHealthMonitor` uses internal mutex locking across concurrent provider worker threads.

## Economic Event Reaction Learning System (Phase 2)

The system includes a persistent SQLite-backed reaction learning engine (`fundamental/history.py`) designed to study the empirical impact of macroeconomic and central bank releases on **BTCUSDT**.

### Standardized Horizons

| Horizon | Duration | Target Timestamp | Typical Use |
|---|---|---|---|
| `5m` | 300 seconds | $T_{release} + 5\text{m}$ | Initial price impulse and order book reaction |
| `15m` | 900 seconds | $T_{release} + 15\text{m}$ | Initial volatility expansion and early continuation/fade |
| `1h` | 3,600 seconds | $T_{release} + 1\text{h}$ | Intermediate trend formation |
| `4h` | 14,400 seconds | $T_{release} + 4\text{h}$ | Intraday market absorption |
| `24h` | 86,400 seconds | $T_{release} + 24\text{h}$ | Multi-session structural price adjustment |

### Quantitative Metrics Tracked & Data Integrity Rules

1. **Pre-Event Baseline (Zero Look-Ahead Rule):**
   - Strictly captured from the single completed 1-minute candle prior to the event release time.
   - Enforces $Close \le T_{release}$ and $Open < T_{release}$. Any candle that overlaps the release timestamp (for example, a 12:30:00–12:30:59.999 candle when an event releases at 12:30:30) is strictly rejected.
   - Maximum lookback is 15 minutes ($T_{release} - Close \le 15\text{m}$). Older candles are rejected as stale.
   - Live price substitution is strictly prohibited: baselines are only established from verified, closed historical 1m klines.
   - Records `baseline_timestamp`, `baseline_close_timestamp`, `baseline_price`, `baseline_volume`, `baseline_volatility`, and normalized `baseline_volume_rate` (BTC/second).

2. **Double-Boundary Observation Window:**
   - For horizon $H \in \{5\text{m}, 15\text{m}, 1\text{h}, 4\text{h}, 24\text{h}\}$, the candle selection strictly enforces:
     $$\text{Candle } Open \ge T_{release} \quad \text{AND} \quad \text{Candle } Close \le T_{target}$$
   - Any candle opening at or after $T_{target}$, or closing after $T_{target}$, is strictly excluded.

3. **Window Completeness & Gating:**
   - A horizon observation cannot be marked `COMPLETED` before $Now \ge T_{target}$.
   - The window must contain the exact expected 1-minute candle count ($N = \text{duration\_seconds} / 60$).
   - First candle must open at $T_{release}$ (or within 60s), last candle must close at $T_{target}$ (or within 60s), and adjacent candle gaps must not exceed 60 seconds.
   - Incomplete windows are tagged `MISSING_DATA` with a calculated `coverage_ratio`, allowing subsequent recovery/retry if missing klines are backfilled later.

4. **Normalized Volume Rate Calculation:**
   - Volume rates are standardized in consistent physical units (**BTC/second**) across both baseline and window:
     $$R_{base} = \frac{V_{base}}{60}$$
     $$R_{window} = \frac{\sum_{i=1}^{N} V_i}{\text{covered\_seconds}}$$
     $$\Delta Vol_{\%} = \left(\frac{R_{window}}{R_{base}} - 1\right) \times 100$$
   - Zero baseline volume is safely handled without division by zero.

5. **Timestamp Precision Handling:**
   - Releases are tagged with `timestamp_precision`: `EXACT`, `MINUTE`, `DATE_ONLY`, or `UNKNOWN`.
   - `DATE_ONLY` events (such as central bank meeting announcements without explicit release times) are filtered out of intraday (5m, 15m, 1h, 4h, 24h) reaction tracking to prevent false baselining at midnight UTC.

6. **Percentage Return & Realized Volatility:**
   - Percentage Return: $((Close_{target} - Baseline) / Baseline) \times 100$.
   - Window High & Low: $\max(High_{window})$ and $\min(Low_{window})$ across the valid candle window.
   - Realized Volatility: $((High_{window} - Low_{window}) / Baseline) \times 100$, plus 1m log-return standard deviation annualized.
   - Directional Classification: `BULLISH` ($\ge +0.10\%$), `BEARISH` ($\le -0.10\%$), or `NEUTRAL` (within $\pm 0.10\%$ deadband).

7. **Data Quality & Status Monitoring:**
   - Real-time tracking displays granular lifecycle counts:
     $$\text{Total} = \text{Completed} + \text{Ready} + \text{Pending} + \text{Missing}$$
     $$\text{Data Quality } \% = \frac{\text{Completed}}{\text{Completed} + \text{Missing}} \times 100$$

### Research Categories

Events are classified into standard research buckets: `CPI`, `PPI`, `NFP`, `FOMC`, `INTEREST_RATE`, `GDP`, `UNEMPLOYMENT`, and `OTHER`. The engine computes mean/median returns, win rates, and flags small samples ($n < 5$) with interpretive disclaimers.

### Strict OBSERVE Mode

All reaction learning statistics are strictly for research and observation. They are stored in `trading_journal.db` and rendered on dashboards. They **never** independently place trades, flip signals, or size positions.

## What the engine can and cannot know before a release

The bot can know the scheduled release time, consensus, prior data, public nowcasts/leading information, current macro regime, and how similar prior events affected BTC. It can therefore estimate a pre-release BUY/SELL/HOLD bias and confidence. It cannot legitimately know a still-unpublished official CPI/NFP/FOMC value with certainty. Pre-release output is a probability model, not advance access to the official number.

## Future Forex / Gold phase

The final BTC build keeps Binance as its active market-data provider. A provider abstraction and OANDA v20 adapter are included for the later Forex/Gold phase. When that phase is intentionally enabled, local `.env` variables are:

```env
BOT_MARKET_PROVIDER=OANDA
OANDA_API_TOKEN=
OANDA_ACCOUNT_ID=
OANDA_ENVIRONMENT=practice
```

Do not switch the existing BTC main loop to OANDA just by changing the environment variable: strategy symbol profiles, instrument precision, trading sessions, pip/point risk, spreads, and country-specific fundamental mappings must be validated for each Forex/Gold instrument first.
