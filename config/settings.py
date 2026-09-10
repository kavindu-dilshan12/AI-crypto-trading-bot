"""Central runtime settings for the paper-trading bot.

All values are conservative defaults and can be overridden with environment
variables without editing Python files.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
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

# Paper account/risk
INITIAL_PAPER_BALANCE = _env_float("BOT_INITIAL_BALANCE", 10000.0)
RISK_PERCENT = _env_float("BOT_RISK_PERCENT", 2.0)
REWARD_MULTIPLE = _env_float("BOT_REWARD_MULTIPLE", 2.0)
MIN_CONFIDENCE = _env_float("BOT_MIN_CONFIDENCE", 80.0)
MIN_RISK_REWARD = _env_float("BOT_MIN_RISK_REWARD", 1.5)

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
