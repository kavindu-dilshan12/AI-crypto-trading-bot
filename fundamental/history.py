"""Economic Event Reaction Learning and Historical Persistence System.

Tracks macroeconomic and calendar release events and quantifies post-release
BTCUSDT price dynamics across standardized observation horizons:
5m, 15m, 1h, 4h, and 24h.

Metrics tracked at each horizon:
- Price and percentage return from pre-event baseline
- Post-event window high and low prices
- Realized range volatility (%) and 1m return standard deviation
- Cumulative volume and volume rate change relative to baseline
- Directional classification (BULLISH, BEARISH, NEUTRAL)
- Data provenance (LIVE_COLLECTED, HISTORICAL_BACKFILLED, MISSING, PENDING)

All analytics are strictly research-only and observation-mode (OBSERVE).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import numpy as np
import pandas as pd

from config.settings import JOURNAL_DB_FILE, SYMBOL


HORIZONS: Dict[str, int] = {
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "24h": 86400,
}

RESEARCH_CATEGORIES = (
    "CPI",
    "PPI",
    "NFP",
    "FOMC",
    "INTEREST_RATE",
    "GDP",
    "UNEMPLOYMENT",
    "OTHER",
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: Optional[datetime] = None) -> str:
    d = dt or utc_now()
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    else:
        d = d.astimezone(timezone.utc)
    return d.isoformat(timespec="seconds")


def parse_utc_dt(val: Any) -> Optional[datetime]:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.replace(tzinfo=timezone.utc) if val.tzinfo is None else val.astimezone(timezone.utc)
    try:
        ts = pd.Timestamp(val)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        else:
            ts = ts.tz_convert("UTC")
        return ts.to_pydatetime()
    except Exception:
        return None


def classify_research_category(name: str) -> str:
    """Classify economic release title into standard research categories.

    Categories:
    - CPI: Consumer Price Index, Core CPI, PCE Price Index, Core PCE
    - PPI: Producer Price Index, Core PPI
    - NFP: Non-Farm Payrolls, ADP Employment, Private Payrolls
    - FOMC: Federal Open Market Committee rate decisions, statements, minutes
    - INTEREST_RATE: Central bank rate decisions (ECB, BoE, BoJ, BoC)
    - GDP: Real GDP, Preliminary GDP, Advance GDP
    - UNEMPLOYMENT: Unemployment Rate, Initial Jobless Claims, Continuing Claims
    - OTHER: Retail sales, PMIs, trade balance, sentiment surveys
    """
    n = (name or "").lower()
    if any(k in n for k in ("cpi", "consumer price", "core pce", "pce price")):
        return "CPI"
    if any(k in n for k in ("ppi", "producer price")):
        return "PPI"
    if any(k in n for k in ("nonfarm", "non farm", "nfp", "adp employment", "private payroll")):
        return "NFP"
    if any(k in n for k in ("fomc", "federal funds", "fed interest rate")):
        return "FOMC"
    if any(k in n for k in ("interest rate decision", "rate decision", "monetary policy meeting", "official bank rate", "policy rate")):
        return "INTEREST_RATE"
    if any(k in n for k in ("gdp", "gross domestic")):
        return "GDP"
    if any(k in n for k in ("unemployment", "jobless claims", "continuing claims", "initial claims")):
        return "UNEMPLOYMENT"
    return "OTHER"


def determine_direction(return_pct: float, threshold_pct: float = 0.10) -> str:
    """Classify directional price reaction with symmetric deadband."""
    if return_pct >= threshold_pct:
        return "BULLISH"
    if return_pct <= -threshold_pct:
        return "BEARISH"
    return "NEUTRAL"


def calculate_expected_candles(
    release_dt: datetime,
    horizon_secs: int,
) -> Dict[str, Any]:
    """Calculate expected complete 1-minute candles and valid window under strict zero look-ahead.

    Zero Look-Ahead & Boundary Rules:
    1. Candle overlapping release (Open < release_dt and Close > release_dt) is strictly excluded.
    2. Candle closing after target (Close > target_dt) is strictly excluded.

    Discrete 1-minute candle geometry:
    Let release_dt have second component s in [0, 60).
    - If s == 0 (minute-aligned release, e.g. 12:30:00):
      First valid candle opens at release_dt.
      Last valid candle closes at target_dt.
      Total window duration = horizon_secs.
      Expected complete 1m candles = horizon_secs // 60.
      Lost boundary coverage = 0 seconds (0.0%).
      Expected coverage ratio = 1.0 (100.0%).

    - If s > 0 (sub-minute release, e.g. :15, :30, :45 seconds):
      First valid candle must open at or after release_dt:
        first_valid_open = release_dt + (60 - s) seconds (ceil to next full minute).
        (Loses 60 - s seconds at window start to prevent pre-release overlap).
      Last valid candle must close at or before target_dt:
        last_valid_close = target_dt - s seconds (floor to previous full minute).
        (Loses s seconds at window end to prevent post-target look-ahead).
      Total unavoidable lost partial-minute coverage = (60 - s) + s = 60 seconds (1 full minute).
      Representable duration = horizon_secs - 60 seconds.
      Expected complete 1m candles = max(0, (horizon_secs - 60) // 60) = (horizon_secs // 60) - 1.
      Expected coverage ratio = (expected_candles * 60.0) / float(horizon_secs).

    Returns:
      expected_candles: int
      coverage_ratio: float
      lost_seconds: int
      first_valid_open: datetime
      last_valid_close: datetime
      is_minute_aligned: bool
      target_dt: datetime
    """
    if release_dt.tzinfo is None:
        rel = release_dt.replace(tzinfo=timezone.utc)
    else:
        rel = release_dt.astimezone(timezone.utc)

    s = rel.second + (rel.microsecond / 1_000_000.0)
    target_dt = rel + timedelta(seconds=horizon_secs)

    if s == 0.0:
        expected = horizon_secs // 60
        coverage = 1.0
        lost = 0
        first_open = rel
        last_close = target_dt
        aligned = True
    else:
        lost = 60
        expected = max(0, (horizon_secs - 60) // 60)
        coverage = round((expected * 60.0) / float(horizon_secs), 4) if horizon_secs > 0 else 0.0
        first_open = rel + timedelta(seconds=(60.0 - s))
        last_close = target_dt - timedelta(seconds=s)
        aligned = False

    return {
        "expected_candles": expected,
        "coverage_ratio": coverage,
        "lost_seconds": lost,
        "first_valid_open": first_open,
        "last_valid_close": last_close,
        "is_minute_aligned": aligned,
        "target_dt": target_dt,
    }


def compute_reaction_metrics(
    baseline_price: float,
    baseline_volume: float,
    candles: pd.DataFrame,
    horizon_seconds: int,
    *,
    baseline_duration_seconds: float = 60.0,
) -> Dict[str, Any]:
    """Calculate mathematically rigorous price, volatility, and volume reaction metrics.

    Mathematical definitions:
    1. return_pct = ((price - baseline_price) / baseline_price) * 100
    2. window_high = max(High_t) for t in [release, release + horizon]
    3. window_low = min(Low_t) for t in [release, release + horizon]
    4. realized_volatility = ((window_high - window_low) / baseline_price) * 100
    5. return_std = standard deviation of 1-minute log returns over the window * 100
    6. baseline_volume_rate = baseline_volume / baseline_duration_seconds (BTC/second)
    7. window_duration_seconds = sum of actual duration of valid closed candles (seconds)
    8. window_volume_rate = sum(Volume_t) / window_duration_seconds (BTC/second)
    9. volume_change = ((window_volume_rate / baseline_volume_rate) - 1.0) * 100 (if baseline_volume_rate > 0)
    10. directional_reaction = BULLISH (return >= 0.10%), BEARISH (return <= -0.10%), NEUTRAL otherwise
    """
    if baseline_price <= 0.0 or candles is None or candles.empty:
        return {
            "price": None,
            "return_pct": 0.0,
            "window_high": None,
            "window_low": None,
            "realized_volatility": 0.0,
            "return_std": 0.0,
            "volume": 0.0,
            "volume_change": 0.0,
            "baseline_volume_rate": 0.0,
            "window_volume_rate": 0.0,
            "directional_reaction": "NEUTRAL",
            "candle_count": 0,
        }

    candles_sorted = candles.sort_values("Open Time").reset_index(drop=True)
    price = float(candles_sorted.iloc[-1]["Close"])
    return_pct = ((price - baseline_price) / baseline_price) * 100.0

    window_high = float(candles_sorted["High"].max())
    window_low = float(candles_sorted["Low"].min())
    realized_volatility = ((window_high - window_low) / baseline_price) * 100.0

    # 1-minute return volatility (standard deviation of log returns)
    closes = candles_sorted["Close"].astype(float).values
    if len(closes) >= 3:
        log_rets = np.diff(np.log(np.maximum(closes, 1e-9)))
        return_std = float(np.std(log_rets) * 100.0)
    else:
        return_std = 0.0

    total_volume = float(candles_sorted["Volume"].sum())
    
    # Calculate exact covered duration in seconds from candle timestamps
    if "Close Time" in candles_sorted.columns:
        c_open = pd.to_datetime(candles_sorted["Open Time"], utc=True)
        c_close = pd.to_datetime(candles_sorted["Close Time"], utc=True)
        covered_seconds = float(sum((c_close - c_open).dt.total_seconds()))
    else:
        covered_seconds = float(len(candles_sorted) * 60.0)
    
    covered_seconds = max(1.0, covered_seconds)
    base_dur = max(1.0, float(baseline_duration_seconds))
    
    baseline_volume_rate = float(baseline_volume) / base_dur
    window_volume_rate = total_volume / covered_seconds

    if baseline_volume_rate > 0.0:
        volume_change = ((window_volume_rate / baseline_volume_rate) - 1.0) * 100.0
    else:
        volume_change = 0.0

    direction = determine_direction(return_pct)

    return {
        "price": round(price, 2),
        "return_pct": round(return_pct, 4),
        "window_high": round(window_high, 2),
        "window_low": round(window_low, 2),
        "realized_volatility": round(realized_volatility, 4),
        "return_std": round(return_std, 4),
        "volume": round(total_volume, 4),
        "volume_change": round(volume_change, 2),
        "baseline_volume_rate": round(baseline_volume_rate, 6),
        "window_volume_rate": round(window_volume_rate, 6),
        "directional_reaction": direction,
        "candle_count": len(candles_sorted),
    }


def extract_pre_event_baseline(
    release_time_dt: datetime,
    candles: pd.DataFrame,
    lookback_minutes: int = 15,
) -> Optional[Dict[str, Any]]:
    """Extract BTC pre-event baseline strictly before the event release time.

    Quantitative Guarantee:
    - Never uses future candles.
    - Never uses a candle that overlaps the release timestamp.
    - Only candles whose Close Time is strictly <= release_time_dt AND Open Time < release_time_dt are considered.
    - Requires completed, closed 1-minute candle.
    - Handles out-of-order candles and duplicates by sorting and deduplicating on Open Time.
    - Rejects candles older than lookback_minutes to prevent using stale baselines.
    """
    if candles is None or candles.empty or "Open Time" not in candles.columns:
        return None

    # Ensure release_time_dt is UTC aware
    if release_time_dt.tzinfo is None:
        rel_dt = release_time_dt.replace(tzinfo=timezone.utc)
    else:
        rel_dt = release_time_dt.astimezone(timezone.utc)

    df = candles.copy()
    df["open_dt"] = pd.to_datetime(df["Open Time"], utc=True)
    if "Close Time" in df.columns:
        df["close_dt"] = pd.to_datetime(df["Close Time"], utc=True)
    else:
        df["close_dt"] = df["open_dt"] + pd.to_timedelta(1, unit="m")

    # Sort ascending and deduplicate by open_dt keeping the last occurrence
    df = df.sort_values("open_dt").drop_duplicates(subset=["open_dt"], keep="last").reset_index(drop=True)

    # Strictly prior: candle must close at or before release, and open before release
    pre_candles = df[(df["close_dt"] <= rel_dt) & (df["open_dt"] < rel_dt)]
    if pre_candles.empty:
        return None

    baseline_bar = pre_candles.iloc[-1]
    
    # Check that baseline is within lookback_minutes of the release
    gap_seconds = (rel_dt - baseline_bar["close_dt"]).total_seconds()
    if gap_seconds < 0 or gap_seconds > lookback_minutes * 60:
        return None

    baseline_price = float(baseline_bar["Close"])
    baseline_volume = float(baseline_bar["Volume"])
    baseline_high = float(baseline_bar["High"])
    baseline_low = float(baseline_bar["Low"])
    bar_volatility = ((baseline_high - baseline_low) / baseline_price * 100.0) if baseline_price > 0 else 0.0

    return {
        "baseline_price": round(baseline_price, 2),
        "baseline_volume": round(baseline_volume, 4),
        "baseline_volatility": round(bar_volatility, 4),
        "baseline_timestamp": baseline_bar["open_dt"].isoformat(),
        "baseline_close_timestamp": baseline_bar["close_dt"].isoformat(),
        "baseline_timeframe": "1m",
        "baseline_volume_rate": round(baseline_volume / 60.0, 6),
    }


def validate_horizon_candles(
    candles: pd.DataFrame,
    release_dt: Union[datetime, str],
    target_dt: Union[datetime, str],
    horizon_secs: int,
    expected_candles: int,
) -> Dict[str, Any]:
    """Strictly validate that candle data for an observation horizon satisfies 1-minute kline integrity.

    Integrity & Boundary Rules:
    1. Validates each candle duration against Binance 1m kline convention (59.999s or 60.000s).
       Explicit tolerance: 59.90s to 60.05s. Rejects 30s, 2m, or irregular candles.
    2. Rejects malformed timestamps, unparseable strings, and NaT values.
    3. Rejects duplicate open timestamps (no silent deduplication).
    4. Rejects out-of-order candles (no silent sorting).
    5. Rejects overlapping candles (open[i+1] < close[i] - 2ms).
    6. Filters strictly to [release_dt, target_dt] (zero look-ahead, no pre-release overlap).
    7. Requires actual valid candle count to EXACTLY equal expected candle count:
       actual_candles == expected_candles. Rejects both fewer and excess candles.
       Never truncates excess candles to force a match.
    8. Rejects missing intervals / gaps within window (spacing between open times must be 60s +/- 0.10s).
    9. Validates start and end boundary alignment with event release.
    10. Clamps coverage_ratio strictly to [0.0, 1.0] (never > 100%).

    Returns a dict with:
      is_valid: bool
      reason: str
      window_candles: Optional[pd.DataFrame]
      actual_candles: int
      expected_candles: int
      coverage_ratio: float
      provenance: str
    """
    if candles is None or not isinstance(candles, pd.DataFrame) or candles.empty:
        return {
            "is_valid": False,
            "reason": "empty_or_invalid_dataframe",
            "window_candles": None,
            "actual_candles": 0,
            "expected_candles": expected_candles,
            "coverage_ratio": 0.0,
            "provenance": "MISSING",
        }

    if "Open Time" not in candles.columns:
        return {
            "is_valid": False,
            "reason": "missing_open_time_column",
            "window_candles": None,
            "actual_candles": 0,
            "expected_candles": expected_candles,
            "coverage_ratio": 0.0,
            "provenance": "MISSING",
        }

    # Reset index to eliminate duplicate or misaligned index issues
    df = candles.reset_index(drop=True).copy()

    # Parse open timestamps (errors='coerce' turns invalid/unparseable values to NaT)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        open_series = pd.to_datetime(df["Open Time"], utc=True, errors="coerce")
    if open_series.isna().any():
        return {
            "is_valid": False,
            "reason": "malformed_open_time",
            "window_candles": None,
            "actual_candles": 0,
            "expected_candles": expected_candles,
            "coverage_ratio": 0.0,
            "provenance": "MISSING",
        }

    # Parse or synthesize close timestamps
    if "Close Time" in df.columns:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            close_series = pd.to_datetime(df["Close Time"], utc=True, errors="coerce")
        if close_series.isna().any():
            return {
                "is_valid": False,
                "reason": "malformed_close_time",
                "window_candles": None,
                "actual_candles": 0,
                "expected_candles": expected_candles,
                "coverage_ratio": 0.0,
                "provenance": "MISSING",
            }
    else:
        close_series = open_series + pd.to_timedelta(1, unit="m")

    # Step 1: Reject duplicate timestamps (no silent deduplication)
    if open_series.duplicated().any():
        return {
            "is_valid": False,
            "reason": "duplicate_candle_timestamps",
            "window_candles": None,
            "actual_candles": 0,
            "expected_candles": expected_candles,
            "coverage_ratio": 0.0,
            "provenance": "MISSING",
        }

    # Step 2: Reject out-of-order candles (no silent sorting)
    if len(open_series) > 1:
        diffs = open_series.diff().dropna().dt.total_seconds()
        if (diffs <= 0).any():
            return {
                "is_valid": False,
                "reason": "out_of_order_candles",
                "window_candles": None,
                "actual_candles": 0,
                "expected_candles": expected_candles,
                "coverage_ratio": 0.0,
                "provenance": "MISSING",
            }

    # Step 3: Validate candle timeframe duration against Binance 1m convention
    # Duration must be between 59.90s and 60.05s (accepts 59.999s and 60.000s; rejects 30s, 2m, irregular)
    candle_durations = (close_series - open_series).dt.total_seconds()
    if ((candle_durations < 59.90) | (candle_durations > 60.05)).any():
        return {
            "is_valid": False,
            "reason": "invalid_candle_timeframe",
            "window_candles": None,
            "actual_candles": 0,
            "expected_candles": expected_candles,
            "coverage_ratio": 0.0,
            "provenance": "MISSING",
        }

    # Step 4: Reject overlapping candles (consecutive candles where open[i+1] < close[i] - 2ms)
    if len(open_series) > 1:
        overlap = (open_series.iloc[1:].values - close_series.iloc[:-1].values)
        overlap_secs = pd.to_timedelta(overlap).total_seconds()
        if (overlap_secs < -0.002).any():
            return {
                "is_valid": False,
                "reason": "overlapping_candles",
                "window_candles": None,
                "actual_candles": 0,
                "expected_candles": expected_candles,
                "coverage_ratio": 0.0,
                "provenance": "MISSING",
            }

    df["open_dt"] = open_series
    df["close_dt"] = close_series

    # Ensure release_dt and target_dt are UTC datetimes
    if isinstance(release_dt, str):
        rel_dt = parse_utc_dt(release_dt)
    elif release_dt.tzinfo is None:
        rel_dt = release_dt.replace(tzinfo=timezone.utc)
    else:
        rel_dt = release_dt.astimezone(timezone.utc)

    if isinstance(target_dt, str):
        tgt_dt = parse_utc_dt(target_dt)
    elif target_dt.tzinfo is None:
        tgt_dt = target_dt.replace(tzinfo=timezone.utc)
    else:
        tgt_dt = target_dt.astimezone(timezone.utc)

    if rel_dt is None or tgt_dt is None:
        return {
            "is_valid": False,
            "reason": "invalid_release_or_target_dt",
            "window_candles": None,
            "actual_candles": 0,
            "expected_candles": expected_candles,
            "coverage_ratio": 0.0,
            "provenance": "MISSING",
        }

    # Step 5: Filter strictly to observation window [release_dt, target_dt]
    # ZERO LOOK-AHEAD: No candle opening before release, no candle closing after target
    window_mask = (df["open_dt"] >= rel_dt) & (df["close_dt"] <= tgt_dt)
    window_candles = df[window_mask].copy().reset_index(drop=True)
    actual_candles = len(window_candles)

    if actual_candles == 0:
        prov = "NON_REPRESENTABLE_PARTIAL_MINUTE" if expected_candles <= 0 else "MISSING"
        return {
            "is_valid": False,
            "reason": "empty_observation_window",
            "window_candles": None,
            "actual_candles": 0,
            "expected_candles": expected_candles,
            "coverage_ratio": 0.0,
            "provenance": prov,
        }

    # Calculate exact covered duration in seconds from valid candles
    w_durations = (window_candles["close_dt"] - window_candles["open_dt"]).dt.total_seconds().values
    w_covered = float(np.sum(np.where(np.abs(w_durations - 60.0) <= 0.05, 60.0, w_durations)))
    raw_cov = w_covered / float(horizon_secs) if horizon_secs > 0 else 0.0
    actual_coverage_ratio = max(0.0, min(1.0, round(raw_cov, 4)))

    # Determine expected candle count based on event release and candle stream alignment
    rel_s = rel_dt.second + (rel_dt.microsecond / 1_000_000.0)
    first_open = window_candles.iloc[0]["open_dt"]
    last_close = window_candles.iloc[-1]["close_dt"]
    start_offset = (first_open - rel_dt).total_seconds()
    end_offset = (tgt_dt - last_close).total_seconds()

    if rel_s == 0.0 or (abs(start_offset) <= 2.0 and abs(end_offset) <= 2.0):
        # Minute-aligned event or aligned candle stream
        exp_candles = horizon_secs // 60
        missing_start = abs(start_offset) > 2.0
        missing_end = abs(end_offset) > 2.0
    else:
        # Sub-minute release with discrete 1m bars:
        exp_candles = max(0, (horizon_secs - 60) // 60)
        missing_start = start_offset > 60.0 or start_offset < -0.001
        missing_end = end_offset > 60.0 or end_offset < -0.002

    if exp_candles <= 0:
        return {
            "is_valid": False,
            "reason": "non_representable_partial_minute",
            "window_candles": None,
            "actual_candles": actual_candles,
            "expected_candles": 0,
            "coverage_ratio": 0.0,
            "provenance": "NON_REPRESENTABLE_PARTIAL_MINUTE",
        }

    # Step 6: Require actual valid candle count to EXACTLY equal expected candle count
    # Reject both fewer and excess candles (actual_candles > expected_candles is strictly rejected)
    if actual_candles != exp_candles:
        reason = "excess_candles" if actual_candles > exp_candles else "insufficient_candles"
        return {
            "is_valid": False,
            "reason": reason,
            "window_candles": window_candles,
            "actual_candles": actual_candles,
            "expected_candles": exp_candles,
            "coverage_ratio": actual_coverage_ratio,
            "provenance": "MISSING",
        }

    # Step 7: Validate boundary coverage
    if missing_start:
        return {
            "is_valid": False,
            "reason": "missing_start_boundary",
            "window_candles": window_candles,
            "actual_candles": actual_candles,
            "expected_candles": exp_candles,
            "coverage_ratio": actual_coverage_ratio,
            "provenance": "MISSING",
        }

    if missing_end:
        return {
            "is_valid": False,
            "reason": "missing_end_boundary",
            "window_candles": window_candles,
            "actual_candles": actual_candles,
            "expected_candles": exp_candles,
            "coverage_ratio": actual_coverage_ratio,
            "provenance": "MISSING",
        }

    # Step 8: Reject missing intervals / gaps within window
    if len(window_candles) > 1:
        open_diffs = window_candles["open_dt"].diff().dropna().dt.total_seconds()
        # Spacing between consecutive 1m candles must be between 59.90s and 60.10s
        if ((open_diffs < 59.90) | (open_diffs > 60.10)).any():
            return {
                "is_valid": False,
                "reason": "missing_interval_or_irregular_gap",
                "window_candles": window_candles,
                "actual_candles": actual_candles,
                "expected_candles": exp_candles,
                "coverage_ratio": actual_coverage_ratio,
                "provenance": "MISSING",
            }

    return {
        "is_valid": True,
        "reason": "valid",
        "window_candles": window_candles,
        "actual_candles": actual_candles,
        "expected_candles": exp_candles,
        "coverage_ratio": actual_coverage_ratio,
        "provenance": "HISTORICAL_BACKFILLED",
    }


class FundamentalHistory:
    """Durable SQLite storage and analytics engine for economic event reactions.

    Supports schema evolution, pre-event baselines, pending horizon scheduling,
    idempotent completion, and statistical summary reporting by category.
    """

    HORIZONS = HORIZONS

    def __init__(self, db_path: str | Path = JOURNAL_DB_FILE, read_only: bool = False):
        self.db_path = Path(db_path)
        self.read_only = bool(read_only)
        if not self.read_only:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._schema()

    def _connect(self) -> sqlite3.Connection:
        if self.read_only:
            uri = f"file:{self.db_path.resolve()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=10)
            con.row_factory = sqlite3.Row
            return con
        con = sqlite3.connect(self.db_path, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    def _schema(self) -> None:
        """Create tables and apply incremental schema migrations safely."""
        with self._connect() as con:
            # 1. Base events table
            con.execute("""
                CREATE TABLE IF NOT EXISTS fundamental_events (
                    event_key TEXT PRIMARY KEY,
                    release_time TEXT,
                    name TEXT,
                    category TEXT,
                    importance INTEGER,
                    consensus REAL,
                    estimate REAL,
                    actual REAL,
                    previous REAL,
                    pre_score REAL,
                    release_score REAL,
                    source TEXT,
                    baseline_price REAL,
                    created_at TEXT,
                    updated_at TEXT
                )
            """)

            # 2. Base reactions table
            con.execute("""
                CREATE TABLE IF NOT EXISTS fundamental_reactions (
                    event_key TEXT,
                    horizon TEXT,
                    target_time TEXT,
                    price REAL,
                    return_pct REAL,
                    captured_at TEXT,
                    PRIMARY KEY(event_key, horizon)
                )
            """)

            # 3. Additive migrations for fundamental_events
            event_cols = {row["name"] for row in con.execute("PRAGMA table_info(fundamental_events)").fetchall()}
            for col, col_type in (
                ("country", "TEXT"),
                ("currency", "TEXT"),
                ("scheduled_release_time", "TEXT"),
                ("actual_release_time", "TEXT"),
                ("status", "TEXT"),
                ("research_category", "TEXT"),
                ("baseline_volume", "REAL"),
                ("baseline_volatility", "REAL"),
                ("baseline_timestamp", "TEXT"),
                ("baseline_close_timestamp", "TEXT"),
                ("baseline_timeframe", "TEXT"),
                ("baseline_volume_rate", "REAL"),
                ("baseline_provenance", "TEXT"),
                ("timestamp_precision", "TEXT"),
                ("timestamp_source", "TEXT"),
            ):
                if col not in event_cols:
                    con.execute(f"ALTER TABLE fundamental_events ADD COLUMN {col} {col_type}")

            # 4. Additive migrations for fundamental_reactions
            reaction_cols = {row["name"] for row in con.execute("PRAGMA table_info(fundamental_reactions)").fetchall()}
            for col, col_type in (
                ("status", "TEXT"),
                ("window_high", "REAL"),
                ("window_low", "REAL"),
                ("realized_volatility", "REAL"),
                ("return_std", "REAL"),
                ("volume", "REAL"),
                ("volume_change", "REAL"),
                ("directional_reaction", "TEXT"),
                ("data_provenance", "TEXT"),
                ("candle_count", "INTEGER"),
                ("expected_candle_count", "INTEGER"),
                ("coverage_ratio", "REAL"),
                ("baseline_volume_rate", "REAL"),
                ("window_volume_rate", "REAL"),
            ):
                if col not in reaction_cols:
                    con.execute(f"ALTER TABLE fundamental_reactions ADD COLUMN {col} {col_type}")

            con.execute("CREATE INDEX IF NOT EXISTS idx_fe_release ON fundamental_events(release_time)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_fe_category ON fundamental_events(category)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_fe_research_cat ON fundamental_events(research_category)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_fe_precision ON fundamental_events(timestamp_precision)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_fr_status ON fundamental_reactions(status)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_fr_target ON fundamental_reactions(target_time)")

    def upsert_event(self, row: Dict[str, Any]) -> str:
        """Insert or update economic event with full metadata."""
        now_str = utc_iso()
        name = str(row.get("name") or row.get("title") or "Unknown Event")
        release_time = str(row.get("release_time") or row.get("scheduled_release_time") or "")
        event_key = str(row.get("event_key") or "")
        if not event_key:
            import hashlib
            raw = f"{release_time}|{name}|{row.get('country','')}"
            event_key = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

        category = str(row.get("category") or "OTHER")
        research_cat = row.get("research_category") or classify_research_category(name)
        importance = int(row.get("importance") or 0)
        status = str(row.get("status") or ("RELEASED" if row.get("actual") is not None else "SCHEDULED"))
        
        # Timestamp precision and provenance
        raw_prec = str(row.get("timestamp_precision") or row.get("time_precision") or "").strip().upper()
        if raw_prec in ("DATE", "DAY", "DATE_ONLY"):
            timestamp_precision = "DATE_ONLY"
        elif raw_prec in ("EXACT", "SECOND"):
            timestamp_precision = "EXACT"
        elif raw_prec in ("MINUTE",):
            timestamp_precision = "MINUTE"
        elif "T00:00:00" in release_time and not raw_prec:
            timestamp_precision = "DATE_ONLY"
        else:
            timestamp_precision = "EXACT" if raw_prec == "EXACT" else "MINUTE"

        timestamp_source = str(row.get("timestamp_source") or row.get("source") or "Unified Economic Calendar")
        scheduled_release = str(row.get("scheduled_release_time") or release_time)
        actual_release = row.get("actual_release_time")

        with self._connect() as con:
            con.execute("""
                INSERT INTO fundamental_events(
                    event_key, release_time, name, category, importance,
                    consensus, estimate, actual, previous, pre_score, release_score,
                    source, baseline_price, created_at, updated_at,
                    country, currency, scheduled_release_time, actual_release_time,
                    status, research_category, baseline_volume, baseline_volatility,
                    baseline_timestamp, baseline_timeframe,
                    timestamp_precision, timestamp_source, baseline_close_timestamp,
                    baseline_volume_rate, baseline_provenance
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(event_key) DO UPDATE SET
                    actual = COALESCE(excluded.actual, fundamental_events.actual),
                    previous = COALESCE(excluded.previous, fundamental_events.previous),
                    consensus = COALESCE(excluded.consensus, fundamental_events.consensus),
                    estimate = COALESCE(excluded.estimate, fundamental_events.estimate),
                    release_score = COALESCE(excluded.release_score, fundamental_events.release_score),
                    baseline_price = COALESCE(fundamental_events.baseline_price, excluded.baseline_price),
                    baseline_volume = COALESCE(fundamental_events.baseline_volume, excluded.baseline_volume),
                    baseline_volatility = COALESCE(fundamental_events.baseline_volatility, excluded.baseline_volatility),
                    baseline_timestamp = COALESCE(fundamental_events.baseline_timestamp, excluded.baseline_timestamp),
                    baseline_close_timestamp = COALESCE(fundamental_events.baseline_close_timestamp, excluded.baseline_close_timestamp),
                    baseline_timeframe = COALESCE(fundamental_events.baseline_timeframe, excluded.baseline_timeframe),
                    baseline_volume_rate = COALESCE(fundamental_events.baseline_volume_rate, excluded.baseline_volume_rate),
                    baseline_provenance = COALESCE(fundamental_events.baseline_provenance, excluded.baseline_provenance),
                    timestamp_precision = COALESCE(excluded.timestamp_precision, fundamental_events.timestamp_precision),
                    timestamp_source = COALESCE(excluded.timestamp_source, fundamental_events.timestamp_source),
                    scheduled_release_time = COALESCE(excluded.scheduled_release_time, fundamental_events.scheduled_release_time),
                    actual_release_time = COALESCE(excluded.actual_release_time, fundamental_events.actual_release_time),
                    status = excluded.status,
                    updated_at = excluded.updated_at
            """, (
                event_key, release_time, name, category, importance,
                row.get("consensus"), row.get("estimate"), row.get("actual"), row.get("previous"),
                row.get("pre_score"), row.get("release_score"), row.get("source"),
                row.get("baseline_price"), now_str, now_str,
                row.get("country"), row.get("currency"), scheduled_release,
                actual_release,
                status, research_cat, row.get("baseline_volume"), row.get("baseline_volatility"),
                row.get("baseline_timestamp"), row.get("baseline_timeframe") or "1m",
                timestamp_precision, timestamp_source, row.get("baseline_close_timestamp"),
                row.get("baseline_volume_rate"), row.get("baseline_provenance"),
            ))

        # Register pending horizons only if release time is known and timestamp is exact or minute precision
        if release_time and timestamp_precision not in ("DATE_ONLY", "UNKNOWN"):
            self._ensure_horizons_registered(event_key, release_time, timestamp_precision=timestamp_precision)

        return event_key

    def _ensure_horizons_registered(
        self,
        event_key: str,
        release_time_str: str,
        timestamp_precision: str = "EXACT",
    ) -> None:
        """Register PENDING reaction records for all horizons that have not elapsed."""
        if timestamp_precision in ("DATE_ONLY", "UNKNOWN"):
            return
        dt = parse_utc_dt(release_time_str)
        if not dt:
            return
        now_dt = utc_now()
        with self._connect() as con:
            existing = {r["horizon"] for r in con.execute(
                "SELECT horizon FROM fundamental_reactions WHERE event_key=?", (event_key,)
            ).fetchall()}
            for horizon, secs in self.HORIZONS.items():
                if horizon not in existing:
                    exp_info = calculate_expected_candles(dt, secs)
                    target_dt = exp_info["target_dt"]
                    is_past = now_dt >= target_dt
                    status = "PENDING" if not is_past else "READY_FOR_CALCULATION"
                    con.execute("""
                        INSERT OR IGNORE INTO fundamental_reactions(
                            event_key, horizon, target_time, status, data_provenance, captured_at,
                            expected_candle_count, coverage_ratio
                        ) VALUES (?,?,?,?,?,?,?,?)
                    """, (
                        event_key, horizon, utc_iso(target_dt), status, "PENDING", utc_iso(),
                        exp_info["expected_candles"], exp_info["coverage_ratio"],
                    ))

    def _update_elapsed_pending(self, now_dt: Optional[datetime] = None) -> None:
        """Transition PENDING reactions to READY_FOR_CALCULATION once target time has elapsed."""
        now_str = utc_iso(now_dt or utc_now())
        with self._connect() as con:
            con.execute("""
                UPDATE fundamental_reactions
                SET status = 'READY_FOR_CALCULATION'
                WHERE status = 'PENDING' AND target_time <= ?
            """, (now_str,))

    def set_baseline(
        self,
        event_key: str,
        price: float,
        *,
        volume: Optional[float] = None,
        volatility: Optional[float] = None,
        timestamp: Optional[str] = None,
        close_timestamp: Optional[str] = None,
        timeframe: str = "1m",
        volume_rate: Optional[float] = None,
        provenance: str = "HISTORICAL_1M",
    ) -> None:
        """Record the pre-event BTC baseline price and metrics."""
        now_str = utc_iso()
        with self._connect() as con:
            con.execute("""
                UPDATE fundamental_events SET
                    baseline_price = ?,
                    baseline_volume = COALESCE(?, baseline_volume),
                    baseline_volatility = COALESCE(?, baseline_volatility),
                    baseline_timestamp = COALESCE(?, baseline_timestamp),
                    baseline_close_timestamp = COALESCE(?, baseline_close_timestamp),
                    baseline_timeframe = ?,
                    baseline_volume_rate = COALESCE(?, baseline_volume_rate),
                    baseline_provenance = ?,
                    updated_at = ?
                WHERE event_key = ?
            """, (
                float(price), volume, volatility, timestamp, close_timestamp,
                timeframe, volume_rate, provenance, now_str, event_key,
            ))

    def record_baseline_from_candles(
        self,
        event_key: str,
        candles: pd.DataFrame,
    ) -> bool:
        """Extract and persist pre-event baseline using candles strictly prior to release time."""
        event = self.get_event(event_key)
        if not event or not event.get("release_time"):
            return False
        
        # Date-only events cannot have an exact intraday 1-minute baseline
        if str(event.get("timestamp_precision") or "").upper() in ("DATE_ONLY", "UNKNOWN"):
            return False

        release_dt = parse_utc_dt(event["release_time"])
        if not release_dt:
            return False

        baseline = extract_pre_event_baseline(release_dt, candles)
        if not baseline:
            return False

        self.set_baseline(
            event_key,
            price=baseline["baseline_price"],
            volume=baseline["baseline_volume"],
            volatility=baseline["baseline_volatility"],
            timestamp=baseline["baseline_timestamp"],
            close_timestamp=baseline.get("baseline_close_timestamp"),
            timeframe=baseline["baseline_timeframe"],
            volume_rate=baseline.get("baseline_volume_rate"),
            provenance="HISTORICAL_1M",
        )
        return True

    def get_event(self, event_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM fundamental_events WHERE event_key=?", (event_key,)).fetchone()
            return dict(row) if row else None

    def get_reaction(self, event_key: str, horizon: str) -> Optional[Dict[str, Any]]:
        """Retrieve stored reaction record for a specific event key and horizon."""
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon=?",
                (event_key, horizon),
            ).fetchone()
            return dict(row) if row else None

    def events_missing_baseline(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Events that occurred or have actual release data but lack pre-event baseline."""
        with self._connect() as con:
            rows = con.execute("""
                SELECT * FROM fundamental_events
                WHERE (actual IS NOT NULL OR release_time <= datetime('now'))
                  AND baseline_price IS NULL
                  AND (timestamp_precision IS NULL OR timestamp_precision NOT IN ('DATE_ONLY', 'UNKNOWN'))
                ORDER BY release_time DESC
                LIMIT ?
            """, (max(1, int(limit)),)).fetchall()
            return [dict(r) for r in rows]

    def due_reactions(self, now_iso: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """List observation horizons whose target time has elapsed but are not yet completed."""
        now_dt = parse_utc_dt(now_iso) if now_iso else utc_now()
        # Synchronize elapsed PENDING horizons to READY_FOR_CALCULATION
        self._update_elapsed_pending(now_dt)
        
        out = []
        with self._connect() as con:
            # Events that have a valid pre-event baseline and exact/minute precision
            events = [
                dict(r) for r in con.execute("""
                    SELECT * FROM fundamental_events
                    WHERE baseline_price IS NOT NULL
                      AND (timestamp_precision IS NULL OR timestamp_precision NOT IN ('DATE_ONLY', 'UNKNOWN'))
                    ORDER BY release_time DESC
                    LIMIT ?
                """, (max(1, int(limit)),)).fetchall()
            ]

            # Existing reactions indexed by (event_key, horizon)
            reactions = {
                (r["event_key"], r["horizon"]): dict(r)
                for r in con.execute("SELECT * FROM fundamental_reactions").fetchall()
            }

        for e in events:
            rel_dt = parse_utc_dt(e["release_time"])
            if not rel_dt:
                continue
            for h, secs in self.HORIZONS.items():
                target_dt = rel_dt + timedelta(seconds=secs)
                rec = reactions.get((e["event_key"], h))
                is_completed = rec and rec.get("status") == "COMPLETED" and rec.get("price") is not None
                if not is_completed and now_dt >= target_dt:
                    out.append({
                        "event_key": e["event_key"],
                        "name": e["name"],
                        "category": e.get("category"),
                        "research_category": e.get("research_category") or classify_research_category(e["name"]),
                        "horizon": h,
                        "release_time": e["release_time"],
                        "target_time": utc_iso(target_dt),
                        "target_dt": target_dt,
                        "baseline_price": float(e["baseline_price"]),
                        "baseline_volume": float(e.get("baseline_volume") or 0.0),
                        "baseline_volatility": float(e.get("baseline_volatility") or 0.0),
                        "current_status": rec.get("status") if rec else "READY_FOR_CALCULATION",
                    })
        return out

    def save_reaction(
        self,
        event_key: str,
        horizon: str,
        target_time: str,
        price: Optional[float],
        baseline: float,
        *,
        window_high: Optional[float] = None,
        window_low: Optional[float] = None,
        realized_volatility: Optional[float] = None,
        return_std: Optional[float] = None,
        volume: Optional[float] = None,
        volume_change: Optional[float] = None,
        directional_reaction: Optional[str] = None,
        data_provenance: str = "LIVE_COLLECTED",
        status: str = "COMPLETED",
        candle_count: Optional[int] = None,
        expected_candle_count: Optional[int] = None,
        coverage_ratio: Optional[float] = None,
        baseline_volume_rate: Optional[float] = None,
        window_volume_rate: Optional[float] = None,
    ) -> None:
        """Persist completed or missing reaction metrics for a horizon."""
        base_f = float(baseline)
        if price is not None and base_f > 0.0:
            p_f = float(price)
            ret_pct = (p_f - base_f) / base_f * 100.0
            direction = directional_reaction or determine_direction(ret_pct)
        else:
            p_f = None
            ret_pct = 0.0
            direction = directional_reaction or "NEUTRAL"

        now_str = utc_iso()

        with self._connect() as con:
            con.execute("""
                INSERT INTO fundamental_reactions(
                    event_key, horizon, target_time, price, return_pct,
                    captured_at, status, window_high, window_low,
                    realized_volatility, return_std, volume, volume_change,
                    directional_reaction, data_provenance, candle_count,
                    expected_candle_count, coverage_ratio,
                    baseline_volume_rate, window_volume_rate
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(event_key, horizon) DO UPDATE SET
                    target_time = excluded.target_time,
                    price = excluded.price,
                    return_pct = excluded.return_pct,
                    captured_at = excluded.captured_at,
                    status = excluded.status,
                    window_high = excluded.window_high,
                    window_low = excluded.window_low,
                    realized_volatility = excluded.realized_volatility,
                    return_std = excluded.return_std,
                    volume = excluded.volume,
                    volume_change = excluded.volume_change,
                    directional_reaction = excluded.directional_reaction,
                    data_provenance = excluded.data_provenance,
                    candle_count = excluded.candle_count,
                    expected_candle_count = excluded.expected_candle_count,
                    coverage_ratio = excluded.coverage_ratio,
                    baseline_volume_rate = excluded.baseline_volume_rate,
                    window_volume_rate = excluded.window_volume_rate
                WHERE NOT (
                    fundamental_reactions.status = 'COMPLETED'
                    AND fundamental_reactions.price IS NOT NULL
                    AND excluded.status = 'MISSING_DATA'
                )
            """, (
                event_key, horizon, target_time, p_f, round(ret_pct, 4) if p_f is not None else None,
                now_str, status, window_high, window_low,
                realized_volatility, return_std, volume, volume_change,
                direction, data_provenance, candle_count,
                expected_candle_count, coverage_ratio,
                baseline_volume_rate, window_volume_rate,
            ))

    def record_completed_reaction_from_candles(
        self,
        event_key: str,
        horizon: str,
        candles: pd.DataFrame,
        *,
        data_provenance: str = "HISTORICAL_BACKFILLED",
        now_dt: Optional[datetime] = None,
    ) -> bool:
        """Calculate and store reaction metrics from a candle window [release, release + horizon].

        Strict Quant Integrity:
        1. Target timestamp must have fully elapsed (no premature completion).
        2. Window filter uses Open Time >= release AND Close Time <= target (zero future look-ahead).
        3. Candle that opens at target and closes after target is strictly excluded.
        4. Validates complete candle coverage (actual == expected, start boundary, end boundary, no gaps).
        5. Incomplete windows are marked MISSING_DATA and never falsely marked COMPLETED.
        6. Volume rate is compared in consistent units (BTC/second).
        """
        event = self.get_event(event_key)
        if not event or event.get("baseline_price") is None:
            return False

        if str(event.get("timestamp_precision") or "").upper() in ("DATE_ONLY", "UNKNOWN"):
            return False

        horizon_secs = self.HORIZONS.get(horizon)
        if not horizon_secs:
            return False

        release_dt = parse_utc_dt(event["release_time"])
        if not release_dt:
            return False

        exp_info = calculate_expected_candles(release_dt, horizon_secs)
        expected_candles = exp_info["expected_candles"]
        target_dt = exp_info["target_dt"]
        first_valid_open = exp_info["first_valid_open"]
        last_valid_close = exp_info["last_valid_close"]

        # Check that observation window has fully elapsed
        current_time = now_dt or utc_now()
        if current_time < target_dt:
            # Future horizon cannot be marked complete before its time has elapsed
            return False

        baseline_price = float(event["baseline_price"])
        baseline_volume = float(event.get("baseline_volume") or 0.0)

        # Validate candle data with strict 1-minute timeframe and sequence integrity
        val = validate_horizon_candles(
            candles=candles,
            release_dt=release_dt,
            target_dt=target_dt,
            horizon_secs=horizon_secs,
            expected_candles=expected_candles,
        )

        if not val["is_valid"]:
            # Incomplete or invalid data must NOT become COMPLETED!
            # Persistence Guard: An invalid or incomplete candle batch must NEVER
            # downgrade or overwrite an already validly COMPLETED historical observation.
            existing = self.get_reaction(event_key, horizon)
            if existing and existing.get("status") == "COMPLETED" and existing.get("price") is not None:
                return False

            self.save_reaction(
                event_key=event_key,
                horizon=horizon,
                target_time=utc_iso(target_dt),
                price=None,
                baseline=baseline_price,
                status="MISSING_DATA",
                data_provenance=val.get("provenance", "MISSING"),
                expected_candle_count=val.get("expected_candles", expected_candles),
                candle_count=val.get("actual_candles", 0),
                coverage_ratio=val.get("coverage_ratio", 0.0),
            )
            return False

        window_candles = val["window_candles"]
        actual_candles = val["actual_candles"]
        actual_coverage_ratio = val["coverage_ratio"]
        expected_candles = val["expected_candles"]

        # Compute reaction metrics on complete window
        metrics = compute_reaction_metrics(
            baseline_price=baseline_price,
            baseline_volume=baseline_volume,
            candles=window_candles,
            horizon_seconds=horizon_secs,
            baseline_duration_seconds=60.0,
        )
        if metrics["price"] is None:
            return False

        self.save_reaction(
            event_key=event_key,
            horizon=horizon,
            target_time=utc_iso(target_dt),
            price=metrics["price"],
            baseline=baseline_price,
            window_high=metrics["window_high"],
            window_low=metrics["window_low"],
            realized_volatility=metrics["realized_volatility"],
            return_std=metrics["return_std"],
            volume=metrics["volume"],
            volume_change=metrics["volume_change"],
            directional_reaction=metrics["directional_reaction"],
            data_provenance=data_provenance,
            status="COMPLETED",
            candle_count=actual_candles,
            expected_candle_count=expected_candles,
            coverage_ratio=actual_coverage_ratio,
            baseline_volume_rate=metrics["baseline_volume_rate"],
            window_volume_rate=metrics["window_volume_rate"],
        )
        return True

    def reaction_counts(self) -> Dict[str, Any]:
        """Aggregate reaction counts by status for transparent dashboard and health monitoring.

        Important:
        The Data Quality metric applies strictly to matured/evaluated observations
        (completed + missing_data). Pending and ready observations represent active
        or uncalculated horizons whose final data outcome has not yet matured.
        When evaluated (completed + missing_data) == 0, data_quality_pct is None (Quality: N/A).
        """
        self._update_elapsed_pending()
        with self._connect() as con:
            rows = con.execute("""
                SELECT status, COUNT(*) as cnt
                FROM fundamental_reactions
                GROUP BY status
            """).fetchall()
        counts = {r["status"]: int(r["cnt"]) for r in rows}
        total = sum(counts.values())
        pending = counts.get("PENDING", 0)
        ready = counts.get("READY_FOR_CALCULATION", 0)
        completed = counts.get("COMPLETED", 0)
        missing = counts.get("MISSING_DATA", 0)
        evaluated = completed + missing
        quality = round((completed / evaluated * 100.0), 1) if evaluated > 0 else None
        return {
            "total": total,
            "pending": pending,
            "ready": ready,
            "completed": completed,
            "missing_data": missing,
            "matured": evaluated,
            "data_quality_pct": quality,
        }

    def get_ready_reactions(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Return horizons whose observation time has elapsed and are ready for calculation."""
        self._update_elapsed_pending()
        with self._connect() as con:
            rows = con.execute("""
                SELECT r.event_key, r.horizon, r.target_time, r.status, r.data_provenance,
                       e.name, e.category, e.research_category, e.release_time, e.baseline_price
                FROM fundamental_reactions r
                JOIN fundamental_events e ON e.event_key = r.event_key
                WHERE r.status = 'READY_FOR_CALCULATION'
                ORDER BY r.target_time ASC
                LIMIT ?
            """, (max(1, int(limit)),)).fetchall()
            return [dict(r) for r in rows]

    def get_pending_reactions(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Return all horizons currently awaiting elapsed time."""
        self._update_elapsed_pending()
        with self._connect() as con:
            rows = con.execute("""
                SELECT r.event_key, r.horizon, r.target_time, r.status, r.data_provenance,
                       e.name, e.category, e.research_category, e.release_time, e.baseline_price
                FROM fundamental_reactions r
                JOIN fundamental_events e ON e.event_key = r.event_key
                WHERE r.status = 'PENDING'
                ORDER BY r.target_time ASC
                LIMIT ?
            """, (max(1, int(limit)),)).fetchall()
            return [dict(r) for r in rows]

    def get_completed_reactions(
        self,
        category: Optional[str] = None,
        horizon: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Return completed reaction records with metadata."""
        query = """
            SELECT r.*, e.name, e.category, e.research_category, e.release_time,
                   e.importance, e.actual, e.consensus, e.previous
            FROM fundamental_reactions r
            JOIN fundamental_events e ON e.event_key = r.event_key
            WHERE r.status = 'COMPLETED'
        """
        params = []
        if category:
            query += " AND (e.category = ? OR e.research_category = ?)"
            params.extend([category, category])
        if horizon:
            query += " AND r.horizon = ?"
            params.append(horizon)
        query += " ORDER BY r.captured_at DESC LIMIT ?"
        params.append(max(1, int(limit)))

        with self._connect() as con:
            rows = con.execute(query, tuple(params)).fetchall()
            return [dict(r) for r in rows]

    def similar_stats(self, category: str, horizon: str = "1h") -> Dict[str, Any]:
        """Backward-compatible quick summary for a category and horizon."""
        with self._connect() as con:
            rows = con.execute("""
                SELECT r.return_pct FROM fundamental_reactions r
                JOIN fundamental_events e ON e.event_key = r.event_key
                WHERE (e.category = ? OR e.research_category = ?)
                  AND r.horizon = ?
                  AND r.status = 'COMPLETED'
                ORDER BY e.release_time DESC LIMIT 100
            """, (category, category, horizon)).fetchall()

        vals = [float(r[0]) for r in rows if r[0] is not None]
        if not vals:
            return {"count": 0, "mean_return_pct": 0.0, "median_return_pct": 0.0}
        vals_sorted = sorted(vals)
        n = len(vals)
        median = vals_sorted[n // 2] if n % 2 else (vals_sorted[n // 2 - 1] + vals_sorted[n // 2]) / 2.0
        return {
            "count": n,
            "mean_return_pct": round(sum(vals) / n, 4),
            "median_return_pct": round(median, 4),
        }

    def category_analytics(
        self,
        category: Optional[str] = None,
        horizon: str = "1h",
        min_sample_size: int = 5,
    ) -> Dict[str, Any]:
        """Comprehensive statistical analytics for economic release reactions.

        Calculates sample size, mean/median return, positive/negative/neutral frequencies,
        volatility range, volume change, and explicitly flags small-sample regimes.
        """
        reactions = self.get_completed_reactions(category=category, horizon=horizon, limit=500)
        n = len(reactions)
        if n == 0:
            return {
                "category": category or "ALL",
                "horizon": horizon,
                "sample_count": 0,
                "mean_return_pct": 0.0,
                "median_return_pct": 0.0,
                "positive_frequency_pct": 0.0,
                "negative_frequency_pct": 0.0,
                "neutral_frequency_pct": 0.0,
                "mean_volatility_pct": 0.0,
                "mean_volume_change_pct": 0.0,
                "max_return_pct": 0.0,
                "min_return_pct": 0.0,
                "is_small_sample": True,
                "interpretive_note": "No historical observations recorded yet.",
            }

        returns = [float(r["return_pct"]) for r in reactions if r.get("return_pct") is not None]
        volatilities = [float(r["realized_volatility"]) for r in reactions if r.get("realized_volatility") is not None]
        vol_changes = [float(r["volume_change"]) for r in reactions if r.get("volume_change") is not None]
        directions = [str(r.get("directional_reaction") or "NEUTRAL") for r in reactions]

        mean_ret = sum(returns) / n if returns else 0.0
        sorted_rets = sorted(returns)
        median_ret = sorted_rets[n // 2] if n % 2 else (sorted_rets[n // 2 - 1] + sorted_rets[n // 2]) / 2.0

        pos_count = sum(1 for d in directions if d == "BULLISH")
        neg_count = sum(1 for d in directions if d == "BEARISH")
        neut_count = sum(1 for d in directions if d == "NEUTRAL")

        mean_vol = sum(volatilities) / len(volatilities) if volatilities else 0.0
        mean_vol_chg = sum(vol_changes) / len(vol_changes) if vol_changes else 0.0

        is_small = n < min_sample_size
        note = (
            f"Small sample (n={n} < {min_sample_size}); observation only, not predictive."
            if is_small
            else f"Historical sample n={n}. Macro reactions are non-stationary; past patterns do not guarantee future movement."
        )

        return {
            "category": category or "ALL",
            "horizon": horizon,
            "sample_count": n,
            "mean_return_pct": round(mean_ret, 4),
            "median_return_pct": round(median_ret, 4),
            "positive_frequency_pct": round((pos_count / n) * 100.0, 1),
            "negative_frequency_pct": round((neg_count / n) * 100.0, 1),
            "neutral_frequency_pct": round((neut_count / n) * 100.0, 1),
            "mean_volatility_pct": round(mean_vol, 4),
            "mean_volume_change_pct": round(mean_vol_chg, 2),
            "max_return_pct": round(max(returns), 4) if returns else 0.0,
            "min_return_pct": round(min(returns), 4) if returns else 0.0,
            "is_small_sample": is_small,
            "interpretive_note": note,
        }

    def format_reaction_report(self, horizon: str = "1h") -> str:
        """Generate human-readable research report across major macro categories."""
        lines = [
            "=" * 105,
            f"ECONOMIC EVENT REACTION RESEARCH REPORT — HORIZON: {horizon} (OBSERVE MODE)",
            "=" * 105,
            f"{'CATEGORY':<16} {'SAMPLE (n)':<12} {'MEAN RET':<12} {'MEDIAN RET':<12} {'BULL / BEAR / NEUT %':<24} {'VOLATILITY':<14} {'VOL CHG'}",
            "-" * 105,
        ]

        for cat in RESEARCH_CATEGORIES:
            stats = self.category_analytics(category=cat, horizon=horizon)
            n = stats["sample_count"]
            if n == 0:
                lines.append(f"{cat:<16} {n:<12} {'-':<12} {'-':<12} {'- / - / -':<24} {'-':<14} {'-'}")
                continue
            freq_str = f"{stats['positive_frequency_pct']:.0f}% / {stats['negative_frequency_pct']:.0f}% / {stats['neutral_frequency_pct']:.0f}%"
            lines.append(
                f"{cat:<16} {n:<12} {stats['mean_return_pct']:+7.3f}%    "
                f"{stats['median_return_pct']:+7.3f}%    {freq_str:<24} "
                f"{stats['mean_volatility_pct']:6.3f}%        {stats['mean_volume_change_pct']:+6.1f}%"
            )

        lines.extend([
            "-" * 105,
            "NOTICE: Research context only. Past post-event price reaction is not a predictive guarantee of future price.",
            "=" * 105,
        ])
        return "\n".join(lines)
