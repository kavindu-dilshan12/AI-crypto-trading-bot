"""Central runtime settings for the paper-trading bot.

All values are conservative defaults and can be overridden with environment
variables without editing Python files.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("BOT_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return float(default)
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be numeric.") from exc


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return int(default)
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer.") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return bool(default)
    value = str(raw).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Environment variable {name} must be true/false.")


# Market/data
SYMBOL = os.getenv("BOT_SYMBOL", "BTCUSDT").strip().upper()
DATA_TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "1d", "1w", "1M"]
PRIMARY_TIMEFRAME = "1h"
CANDLE_LIMIT = _env_int("BOT_CANDLE_LIMIT", 300)
PRIMARY_MAX_AGE_SECONDS = _env_int("BOT_PRIMARY_MAX_AGE_SECONDS", 7200)

# Higher-timeframe (HTF) freshness & candle boundary safety (Fix 3C-S3 & Fix 3C-S3.1)
MAX_CANDLE_PUBLICATION_GRACE_SECONDS: int = 300
DEFAULT_CANDLE_PUBLICATION_GRACE_SECONDS: int = 180
HTF_FRESHNESS_ENABLED = _env_bool("BOT_HTF_FRESHNESS_ENABLED", True)


def validate_grace_seconds(val: object) -> int:
    """Validate and enforce the immutable bounds for candle publication grace.

    Accepts integer or integer-valued float in [0, MAX_CANDLE_PUBLICATION_GRACE_SECONDS].
    Rejects booleans, None, non-numeric types, NaN, Inf, negative values, and values > MAX_CANDLE_PUBLICATION_GRACE_SECONDS.
    Returns integer grace seconds.
    """
    if isinstance(val, bool) or val is None:
        raise ValueError(f"Candle publication grace seconds cannot be bool or None: {val!r}")
    if isinstance(val, (int, float)):
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            raise ValueError(f"Candle publication grace seconds must be finite: {val!r}")
        if isinstance(val, float) and not val.is_integer():
            raise ValueError(f"Candle publication grace seconds must be an integer: {val!r}")
        int_val = int(val)
        if int_val < 0:
            raise ValueError(f"Candle publication grace seconds cannot be negative: {int_val}")
        if int_val > MAX_CANDLE_PUBLICATION_GRACE_SECONDS:
            raise ValueError(
                f"Candle publication grace seconds {int_val} exceeds maximum allowed bound of {MAX_CANDLE_PUBLICATION_GRACE_SECONDS}s"
            )
        return int_val
    if isinstance(val, str):
        try:
            parsed = float(val.strip())
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Candle publication grace seconds must be numeric, got: {val!r}") from exc
        return validate_grace_seconds(parsed)
    raise ValueError(f"Candle publication grace seconds must be numeric, got: {type(val).__name__} ({val!r})")


def _env_grace_seconds(name: str, default: int = DEFAULT_CANDLE_PUBLICATION_GRACE_SECONDS) -> int:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return validate_grace_seconds(default)
    try:
        val = float(raw)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Environment variable {name} must be an integer: {raw!r}") from exc
    return validate_grace_seconds(val)


CANDLE_PUBLICATION_GRACE_SECONDS = _env_grace_seconds(
    "BOT_CANDLE_PUBLICATION_GRACE_SECONDS", DEFAULT_CANDLE_PUBLICATION_GRACE_SECONDS
)

# Paper account/risk
INITIAL_PAPER_BALANCE = _env_float("BOT_INITIAL_BALANCE", 10000.0)
RISK_PERCENT = _env_float("BOT_RISK_PERCENT", 2.0)
REWARD_MULTIPLE = _env_float("BOT_REWARD_MULTIPLE", 2.0)
MIN_CONFIDENCE = _env_float("BOT_MIN_CONFIDENCE", 80.0)
MIN_RISK_REWARD = _env_float("BOT_MIN_RISK_REWARD", 1.5)

# Risk Management Hardening (S6.4.1)
HARD_RISK_CEILING_PERCENT: float = 2.00  # Hard ceiling on modeled all-in stop-loss risk
DEFAULT_RISK_SAFETY_BUFFER_PERCENT: float = 0.10  # 0.10% safety margin buffer
DEFAULT_MODELED_RISK_TARGET_PERCENT: float = 1.90  # Default target risk

RISK_SAFETY_BUFFER_PERCENT = _env_float("BOT_RISK_SAFETY_BUFFER_PERCENT", DEFAULT_RISK_SAFETY_BUFFER_PERCENT)
MODELED_RISK_TARGET_PERCENT = _env_float("BOT_MODELED_RISK_TARGET_PERCENT", DEFAULT_MODELED_RISK_TARGET_PERCENT)

# Validate risk configuration boundaries
if not math.isfinite(RISK_SAFETY_BUFFER_PERCENT) or RISK_SAFETY_BUFFER_PERCENT < 0.0:
    raise ValueError(f"BOT_RISK_SAFETY_BUFFER_PERCENT must be a finite non-negative number. Got: {RISK_SAFETY_BUFFER_PERCENT}")
if RISK_SAFETY_BUFFER_PERCENT >= HARD_RISK_CEILING_PERCENT:
    raise ValueError(
        f"BOT_RISK_SAFETY_BUFFER_PERCENT ({RISK_SAFETY_BUFFER_PERCENT}%) must be strictly less than "
        f"HARD_RISK_CEILING_PERCENT ({HARD_RISK_CEILING_PERCENT}%)."
    )

if not math.isfinite(MODELED_RISK_TARGET_PERCENT) or MODELED_RISK_TARGET_PERCENT <= 0.0:
    raise ValueError(f"BOT_MODELED_RISK_TARGET_PERCENT must be a finite positive number. Got: {MODELED_RISK_TARGET_PERCENT}")
if MODELED_RISK_TARGET_PERCENT > HARD_RISK_CEILING_PERCENT:
    raise ValueError(
        f"BOT_MODELED_RISK_TARGET_PERCENT ({MODELED_RISK_TARGET_PERCENT}%) cannot exceed "
        f"HARD_RISK_CEILING_PERCENT ({HARD_RISK_CEILING_PERCENT}%)."
    )

# Phase 3 Policy A / Paper Long + Short: Synthetic SELL entries are prohibited by default (False).
# Permitted only when explicitly enabled via BOT_ALLOW_SYNTHETIC_SELL for a separately approved paper session.
ALLOW_SYNTHETIC_SELL: bool = _env_bool("BOT_ALLOW_SYNTHETIC_SELL", False)

# Trading costs / commission configuration (Fix 3B-S1)
TRADING_COSTS_ENABLED = _env_bool("BOT_TRADING_COSTS_ENABLED", False)
FEE_RATE = _env_float("BOT_FEE_RATE", 0.001)
MAX_FEE_RATE = 0.05  # 5.0% maximum safety bound

if not math.isfinite(FEE_RATE) or FEE_RATE < 0.0:
    raise ValueError(f"BOT_FEE_RATE must be a finite non-negative number. Got: {FEE_RATE}")
if FEE_RATE > MAX_FEE_RATE:
    raise ValueError(f"BOT_FEE_RATE exceeds maximum safety bound of {MAX_FEE_RATE * 100}%. Got: {FEE_RATE}")

# Synthetic spread configuration (Fix 3B-S2A / Fix 3B-S2A.1)
ABSOLUTE_MAX_SPREAD_BPS: float = 500.0
SPREAD_ENABLED = _env_bool("BOT_SPREAD_ENABLED", False)
SPREAD_BPS = _env_float("BOT_SPREAD_BPS", 0.0)
MAX_SPREAD_BPS = _env_float("BOT_MAX_SPREAD_BPS", ABSOLUTE_MAX_SPREAD_BPS)

if not math.isfinite(MAX_SPREAD_BPS) or MAX_SPREAD_BPS <= 0.0:
    raise ValueError(f"BOT_MAX_SPREAD_BPS must be a finite positive number. Got: {MAX_SPREAD_BPS}")
if MAX_SPREAD_BPS > ABSOLUTE_MAX_SPREAD_BPS:
    raise ValueError(f"BOT_MAX_SPREAD_BPS cannot exceed the absolute safety ceiling of {ABSOLUTE_MAX_SPREAD_BPS} bps. Got: {MAX_SPREAD_BPS}")
if not math.isfinite(SPREAD_BPS) or SPREAD_BPS < 0.0:
    raise ValueError(f"BOT_SPREAD_BPS must be a finite non-negative number. Got: {SPREAD_BPS}")
if SPREAD_BPS > MAX_SPREAD_BPS:
    raise ValueError(f"BOT_SPREAD_BPS exceeds maximum safety bound of {MAX_SPREAD_BPS} bps. Got: {SPREAD_BPS}")

# Execution slippage configuration (Fix 3B-S2B)
ABSOLUTE_MAX_SLIPPAGE_BPS: float = 500.0
SLIPPAGE_ENABLED = _env_bool("BOT_SLIPPAGE_ENABLED", False)
SLIPPAGE_BPS = _env_float("BOT_SLIPPAGE_BPS", 0.0)
MAX_SLIPPAGE_BPS = _env_float("BOT_MAX_SLIPPAGE_BPS", 100.0)

if not math.isfinite(MAX_SLIPPAGE_BPS) or MAX_SLIPPAGE_BPS <= 0.0:
    raise ValueError(f"BOT_MAX_SLIPPAGE_BPS must be a finite positive number. Got: {MAX_SLIPPAGE_BPS}")
if MAX_SLIPPAGE_BPS > ABSOLUTE_MAX_SLIPPAGE_BPS:
    raise ValueError(f"BOT_MAX_SLIPPAGE_BPS cannot exceed the absolute safety ceiling of {ABSOLUTE_MAX_SLIPPAGE_BPS} bps. Got: {MAX_SLIPPAGE_BPS}")
if not math.isfinite(SLIPPAGE_BPS) or SLIPPAGE_BPS < 0.0:
    raise ValueError(f"BOT_SLIPPAGE_BPS must be a finite non-negative number. Got: {SLIPPAGE_BPS}")
if SLIPPAGE_BPS > MAX_SLIPPAGE_BPS:
    raise ValueError(f"BOT_SLIPPAGE_BPS exceeds maximum safety bound of {MAX_SLIPPAGE_BPS} bps. Got: {SLIPPAGE_BPS}")

# Live loop
PRICE_POLL_SECONDS = _env_float("BOT_PRICE_POLL_SECONDS", 5.0)
ANALYSIS_INTERVAL_SECONDS = _env_float("BOT_ANALYSIS_INTERVAL_SECONDS", 60.0)
DASHBOARD_INTERVAL_SECONDS = _env_float("BOT_DASHBOARD_INTERVAL_SECONDS", 10.0)
NETWORK_RETRY_SECONDS = _env_float("BOT_NETWORK_RETRY_SECONDS", 10.0)
REQUIRED_SIGNAL_CYCLES = _env_int("BOT_REQUIRED_SIGNAL_CYCLES", 2)

# Entry: pullback/retest/confirmation
PENDING_EXPIRY_SECONDS = _env_int("BOT_PENDING_EXPIRY_SECONDS", 3 * 60 * 60)
ENTRY_RETEST_TOLERANCE_ATR = _env_float("BOT_ENTRY_RETEST_TOLERANCE_ATR", 0.05)
ENTRY_MAX_RETEST_DISTANCE_ATR = _env_float("BOT_ENTRY_MAX_RETEST_DISTANCE_ATR", 0.50)
ENTRY_CONFIRM_ATR = _env_float("BOT_ENTRY_CONFIRM_ATR", 0.05)
ENTRY_MAX_CHASE_ATR = _env_float("BOT_ENTRY_MAX_CHASE_ATR", 0.50)
ENTRY_INVALIDATION_ATR = _env_float("BOT_ENTRY_INVALIDATION_ATR", 0.75)
ENTRY_MIN_LOWER_TF_CONFIRMATIONS = _env_int("BOT_ENTRY_MIN_LOWER_TF_CONFIRMATIONS", 1)


# Advanced price-action / liquidity confluence
# OBSERVE = display/journal only (recommended while collecting paper data).
# GATE    = strong opposite advanced confluence can block a new entry.
# WEIGHT  = advanced confluence can make a small confidence adjustment only.
ADVANCED_ANALYSIS_ENABLED = _env_bool("BOT_ADVANCED_ANALYSIS_ENABLED", True)
ADVANCED_ANALYSIS_MODE = os.getenv("BOT_ADVANCED_MODE", "OBSERVE").strip().upper()
if ADVANCED_ANALYSIS_MODE not in {"OBSERVE", "GATE", "WEIGHT"}:
    raise ValueError("BOT_ADVANCED_MODE must be OBSERVE, GATE, or WEIGHT.")
ADVANCED_BLOCK_OPPOSITE_CONFIDENCE = _env_float("BOT_ADVANCED_BLOCK_OPPOSITE_CONFIDENCE", 65.0)
ADVANCED_CONFIRM_BONUS_MAX = _env_float("BOT_ADVANCED_CONFIRM_BONUS_MAX", 8.0)

# Position management
PARTIAL_TP_ENABLED = _env_bool("BOT_PARTIAL_TP_ENABLED", True)
PARTIAL_TP_R = _env_float("BOT_PARTIAL_TP_R", 1.0)
PARTIAL_CLOSE_FRACTION = _env_float("BOT_PARTIAL_CLOSE_FRACTION", 0.50)
BREAK_EVEN_ENABLED = _env_bool("BOT_BREAK_EVEN_ENABLED", True)
BREAK_EVEN_TRIGGER_R = _env_float("BOT_BREAK_EVEN_TRIGGER_R", 1.0)
BREAK_EVEN_OFFSET_R = _env_float("BOT_BREAK_EVEN_OFFSET_R", 0.0)
TRAILING_STOP_ENABLED = _env_bool("BOT_TRAILING_STOP_ENABLED", True)
TRAILING_TRIGGER_R = _env_float("BOT_TRAILING_TRIGGER_R", 1.5)
TRAILING_DISTANCE_R = _env_float("BOT_TRAILING_DISTANCE_R", 0.75)

# Persistence/journal
PAPER_STATE_FILE = DATA_DIR / "paper_state.json"
RUNTIME_STATE_FILE = DATA_DIR / "runtime_state.json"
JOURNAL_DB_FILE = DATA_DIR / "trading_journal.db"
SIGNALS_CSV_FILE = DATA_DIR / "signals.csv"
TRADES_CSV_FILE = DATA_DIR / "trades.csv"
ADVANCED_SIGNALS_CSV_FILE = DATA_DIR / "advanced_signals.csv"
RUNTIME_STATUS_FILE = DATA_DIR / "runtime_status.json"
VALIDATION_RUNTIME_FILE = DATA_DIR / "validation_runtime.json"



# Lifecycle / gap reconciliation
SIGNAL_STATE_FILE = DATA_DIR / "signal_lifecycle.json"
RECONCILIATION_ENABLED = _env_bool("BOT_RECONCILIATION_ENABLED", True)
RECONCILIATION_INTERVAL = os.getenv("BOT_RECONCILIATION_INTERVAL", "1m").strip() or "1m"
RECONCILIATION_GAP_SECONDS = _env_int("BOT_RECONCILIATION_GAP_SECONDS", 10)
RECONCILIATION_MAX_DAYS = _env_int("BOT_RECONCILIATION_MAX_DAYS", 45)
RECONCILIATION_REQUEST_PAUSE_SECONDS = _env_float("BOT_RECONCILIATION_REQUEST_PAUSE_SECONDS", 0.08)

# Fundamental / macro intelligence. OBSERVE is intentionally the default.
FUNDAMENTAL_ENABLED = _env_bool("BOT_FUNDAMENTAL_ENABLED", True)
_raw_fundamental_mode = os.getenv("BOT_FUNDAMENTAL_MODE")
if _raw_fundamental_mode is None or not _raw_fundamental_mode.strip():
    FUNDAMENTAL_MODE = "OBSERVE"
else:
    _normalized_fundamental_mode = _raw_fundamental_mode.strip().upper()
    if _normalized_fundamental_mode != "OBSERVE":
        raise ValueError(
            f"Invalid BOT_FUNDAMENTAL_MODE='{_raw_fundamental_mode}'. "
            "Under project safety policy, Fundamental decision integration is permanently OBSERVE-only. "
            "Prohibited modes (GATE, WEIGHT, PRE_EVENT_PAPER) cannot alter technical decisions or financial execution."
        )
    FUNDAMENTAL_MODE = "OBSERVE"
FUNDAMENTAL_REFRESH_SECONDS = _env_int("BOT_FUNDAMENTAL_REFRESH_SECONDS", 60)
FUNDAMENTAL_FAST_REFRESH_SECONDS = _env_int("BOT_FUNDAMENTAL_FAST_REFRESH_SECONDS", 15)
FUNDAMENTAL_FAST_WINDOW_MINUTES = _env_int("BOT_FUNDAMENTAL_FAST_WINDOW_MINUTES", 20)
FUNDAMENTAL_SLOW_CONTEXT_SECONDS = _env_int("BOT_FUNDAMENTAL_SLOW_CONTEXT_SECONDS", 1800)
FUNDAMENTAL_EVENT_LOOKAHEAD_HOURS = _env_float("BOT_FUNDAMENTAL_EVENT_LOOKAHEAD_HOURS", 48.0)
FUNDAMENTAL_EVENT_GUARD_MINUTES = _env_int("BOT_FUNDAMENTAL_EVENT_GUARD_MINUTES", 30)
FUNDAMENTAL_EVENT_COOLDOWN_MINUTES = _env_int("BOT_FUNDAMENTAL_EVENT_COOLDOWN_MINUTES", 10)
FUNDAMENTAL_BLOCK_OPPOSITE_CONFIDENCE = _env_float("BOT_FUNDAMENTAL_BLOCK_OPPOSITE_CONFIDENCE", 70.0)
FUNDAMENTAL_CONFIRM_BONUS_MAX = _env_float("BOT_FUNDAMENTAL_CONFIRM_BONUS_MAX", 10.0)
FUNDAMENTAL_PRE_EVENT_MIN_CONFIDENCE = _env_float("BOT_FUNDAMENTAL_PRE_EVENT_MIN_CONFIDENCE", 80.0)
FUNDAMENTAL_HTTP_TIMEOUT_SECONDS = _env_float("BOT_FUNDAMENTAL_HTTP_TIMEOUT_SECONDS", 10.0)
FUNDAMENTAL_CACHE_FILE = DATA_DIR / "fundamental_cache.json"
FUNDAMENTAL_EVENTS_CSV_FILE = DATA_DIR / "fundamental_events.csv"
FUNDAMENTAL_SOURCES_CSV_FILE = DATA_DIR / "fundamental_sources.csv"

# Optional provider credentials. Missing keys never crash paper mode; the source
# is marked unavailable and the fundamental engine degrades to the remaining sources.
TRADING_ECONOMICS_API_KEY = os.getenv("TRADING_ECONOMICS_API_KEY", "").strip()
FRED_API_KEY = os.getenv("FRED_API_KEY", "").strip()
# BLS registered v2 key is commonly named BLS_REGISTRATION_KEY; keep the
# older BLS_API_KEY name as a backwards-compatible fallback.
BLS_API_KEY = (os.getenv("BLS_REGISTRATION_KEY", "") or os.getenv("BLS_API_KEY", "")).strip()
BEA_API_KEY = os.getenv("BEA_API_KEY", "").strip()
COINMARKETCAL_API_KEY = os.getenv("COINMARKETCAL_API_KEY", "").strip()
FMP_API_KEY = os.getenv("FMP_API_KEY", "").strip()


# Phase 1 free/public fundamental providers.
# CFTC and GDELT do not require a paid subscription or API key. A Socrata
# app token is optional and is only needed if the public CFTC endpoint becomes
# throttled for the user's network.
CFTC_COT_ENABLED = _env_bool("CFTC_COT_ENABLED", True)
CFTC_COT_API_BASE = os.getenv(
    "CFTC_COT_API_BASE", "https://publicreporting.cftc.gov/resource"
).strip().rstrip("/")
CFTC_COT_APP_TOKEN = os.getenv("CFTC_COT_APP_TOKEN", "").strip()
CFTC_COT_TFF_FUTURES_ONLY_DATASET = os.getenv(
    "CFTC_COT_TFF_FUTURES_ONLY_DATASET", "gpe5-46if"
).strip()
CFTC_COT_TFF_COMBINED_DATASET = os.getenv(
    "CFTC_COT_TFF_COMBINED_DATASET", "yw9f-hn96"
).strip()
CFTC_COT_DISAGG_FUTURES_ONLY_DATASET = os.getenv(
    "CFTC_COT_DISAGG_FUTURES_ONLY_DATASET", "72hh-3qpy"
).strip()
CFTC_COT_DISAGG_COMBINED_DATASET = os.getenv(
    "CFTC_COT_DISAGG_COMBINED_DATASET", "kh3c-gbw2"
).strip()
CFTC_COT_LOOKBACK_WEEKS = _env_int("CFTC_COT_LOOKBACK_WEEKS", 156)
CFTC_COT_MARKETS = os.getenv(
    "CFTC_COT_MARKETS",
    "BTC=BITCOIN|GOLD=GOLD|EUR=EURO FX|JPY=JAPANESE YEN|GBP=BRITISH POUND|DXY=U.S. DOLLAR INDEX",
).strip()

ECONOMIC_CALENDAR_ENABLED = _env_bool("ECONOMIC_CALENDAR_ENABLED", True)
ECONOMIC_CALENDAR_FRED = _env_bool("ECONOMIC_CALENDAR_FRED", True)
ECONOMIC_CALENDAR_BLS = _env_bool("ECONOMIC_CALENDAR_BLS", True)
ECONOMIC_CALENDAR_BEA = _env_bool("ECONOMIC_CALENDAR_BEA", True)
ECONOMIC_CALENDAR_FED = _env_bool("ECONOMIC_CALENDAR_FED", True)
ECONOMIC_CALENDAR_ECB = _env_bool("ECONOMIC_CALENDAR_ECB", True)
ECONOMIC_CALENDAR_BOE = _env_bool("ECONOMIC_CALENDAR_BOE", True)
ECONOMIC_CALENDAR_BOJ = _env_bool("ECONOMIC_CALENDAR_BOJ", True)
ECONOMIC_CALENDAR_BOC = _env_bool("ECONOMIC_CALENDAR_BOC", True)
ECONOMIC_CALENDAR_DAYS_AHEAD = _env_int("ECONOMIC_CALENDAR_DAYS_AHEAD", 14)

GDELT_NEWS_ENABLED = _env_bool("GDELT_NEWS_ENABLED", True)
CRYPTO_FEAR_GREED_ENABLED = _env_bool("CRYPTO_FEAR_GREED_ENABLED", True)
GDELT_DOC_API_BASE = os.getenv(
    "GDELT_DOC_API_BASE", "https://api.gdeltproject.org/api/v2/doc/doc"
).strip()
GDELT_CONTEXT_API_BASE = os.getenv(
    "GDELT_CONTEXT_API_BASE", "https://api.gdeltproject.org/api/v2/context/context"
).strip()
GDELT_TIMESPAN = os.getenv("GDELT_TIMESPAN", "24h").strip()
GDELT_MAX_RECORDS = _env_int("GDELT_MAX_RECORDS", 75)
GDELT_REFRESH_MINUTES = _env_int("GDELT_REFRESH_MINUTES", 15)
GDELT_QUERIES = os.getenv(
    "GDELT_QUERIES",
    'BTC:("bitcoin" OR "btc" OR "cryptocurrency" OR "crypto");'
    'MACRO:("Federal Reserve" OR FOMC OR CPI OR inflation OR payrolls OR "nonfarm payrolls" OR Treasury OR yields);'
    'FXGOLD:(dollar OR euro OR yen OR pound OR forex OR gold OR bullion)',
).strip()

# Future multi-asset provider abstraction. The current production path remains
# Binance/BTC until the dedicated Forex/Gold phase is intentionally enabled.
MARKET_PROVIDER = os.getenv("BOT_MARKET_PROVIDER", "BINANCE").strip().upper()
OANDA_API_TOKEN = os.getenv("OANDA_API_TOKEN", "").strip()
OANDA_ACCOUNT_ID = os.getenv("OANDA_ACCOUNT_ID", "").strip()
OANDA_ENVIRONMENT = os.getenv("OANDA_ENVIRONMENT", "practice").strip().lower()

# Long-run validation gates. These are paper-validation gates only; passing
# them does not enable or recommend real-money trading automatically.
VALIDATION_MIN_TRADES = _env_int("BOT_VALIDATION_MIN_TRADES", 30)
VALIDATION_MIN_RUNTIME_HOURS = _env_float("BOT_VALIDATION_MIN_RUNTIME_HOURS", 24.0)
VALIDATION_MIN_PROFIT_FACTOR = _env_float("BOT_VALIDATION_MIN_PROFIT_FACTOR", 1.20)
VALIDATION_MAX_DRAWDOWN = _env_float("BOT_VALIDATION_MAX_DRAWDOWN", 10.0)
VALIDATION_MIN_EXPECTANCY = _env_float("BOT_VALIDATION_MIN_EXPECTANCY", 0.0)
VALIDATION_MIN_ROI = _env_float("BOT_VALIDATION_MIN_ROI", 0.0)

# Backtest
BACKTEST_INITIAL_BALANCE = _env_float("BOT_BACKTEST_INITIAL_BALANCE", INITIAL_PAPER_BALANCE)
BACKTEST_LIMIT = _env_int("BOT_BACKTEST_LIMIT", 50000)
BACKTEST_RESULTS_CSV = DATA_DIR / "backtest_trades.csv"
BACKTEST_REPORT_JSON = DATA_DIR / "backtest_report.json"
BACKTEST_TUNING_JSON = DATA_DIR / "backtest_tuning.json"

# Optional premium / specialist macro sources.
CME_FEDWATCH_API_URL = os.getenv("CME_FEDWATCH_API_URL", "").strip()
CME_FEDWATCH_API_TOKEN = os.getenv("CME_FEDWATCH_API_TOKEN", "").strip()
CLEVELAND_NOWCAST_ENABLED = _env_bool("BOT_CLEVELAND_NOWCAST_ENABLED", True)
ATLANTA_GDPNOW_ENABLED = _env_bool("BOT_ATLANTA_GDPNOW_ENABLED", True)
