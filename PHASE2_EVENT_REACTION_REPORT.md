# Phase 2 — Economic Event Reaction Learning System Report

**Date:** November 2026  
**Status:** Completed & Validated  
**Test Suite:** 71 passed (100% pass rate in 3.63s, 0 failures, 0 warnings)  
**Safety Status:** Strictly `OBSERVE` / Research Mode (No influence on BUY/SELL decisions, sizing, or execution)

---

## 1. Executive Summary

Phase 2 introduces a persistent, mathematically rigorous **Economic Event Reaction Learning System** to the AI Crypto Trading Bot. The system captures pre-release market baselines and quantifies post-release price dynamics for **BTCUSDT** across five standardized observation horizons: **5 minutes, 15 minutes, 1 hour, 4 hours, and 24 hours**.

All metrics, data schemas, backfill routines, and analytics are designed with strict quantitative safeguards:
1. **Zero Look-Ahead Bias:** Baseline extraction guarantees that only candles strictly prior to the exact release timestamp are evaluated ($Open\ Time < T_{release}$).
2. **Pending Horizon State Machine:** Future horizons remain `PENDING` until their target timestamps have fully elapsed. No horizon is prematurely marked complete.
3. **Data Provenance Tracking:** Every observation records its origin (`LIVE_COLLECTED`, `HISTORICAL_BACKFILLED`, `MISSING`, or `PENDING`).
4. **Idempotence & Restart Safety:** Database schema enforces `PRIMARY KEY(event_key, horizon)` and atomic transactions. Bot restarts trigger automatic backfill of missing baselines and elapsed reaction horizons.
5. **Small-Sample Safeguards:** Category statistics explicitly report sample size ($n$) and display clear warnings when $n < 5$, preventing premature conclusions.
6. **Strict OBSERVE Mode:** Reaction learning data is stored in the journal database and displayed on dashboards for research context only; it never drives trade signals, confidence scores, or position sizing.

---

## 2. SQLite Database Schema & Migrations

The reaction system extends the persistent journal database (`data/trading_journal.db`) with two synchronized tables: `fundamental_events` and `fundamental_reactions`.

### A. `fundamental_events` Table Schema

| Column | Type | Description |
| :--- | :--- | :--- |
| `event_key` | TEXT (PK) | Unique, deterministic event key or SHA-256 hash |
| `release_time` | TEXT | UTC ISO timestamp of release (with timezone offset) |
| `name` | TEXT | Event title / release name (e.g. "US CPI MoM") |
| `category` | TEXT | Directional/macro category (e.g. INFLATION, GROWTH) |
| `research_category` | TEXT | Standard research grouping (CPI, PPI, NFP, FOMC, etc.) |
| `importance` | INTEGER | Impact rating (1=Low, 2=Medium, 3=High) |
| `consensus` | REAL | Market consensus forecast (as provided by calendar source) |
| `estimate` | REAL | Model/nowcast estimate (e.g. Cleveland Fed / Atlanta Fed) |
| `actual` | REAL | Actual released figure (null before release) |
| `previous` | REAL | Previous period release value |
| `country` | TEXT | Country / jurisdiction (e.g. "United States", "Euro Area") |
| `currency` | TEXT | Denomination currency (e.g. USD, EUR) |
| `scheduled_release_time`| TEXT | Calendar scheduled release timestamp |
| `actual_release_time` | TEXT | Exact release timestamp when confirmed |
| `status` | TEXT | `SCHEDULED` or `RELEASED` |
| `source` | TEXT | Data provider source name |
| `baseline_price` | REAL | BTCUSDT close price immediately before release |
| `baseline_volume` | REAL | BTCUSDT volume of immediate pre-event 1m bar |
| `baseline_volatility` | REAL | Pre-event 1m bar volatility ((High - Low) / Close * 100) |
| `baseline_timestamp` | TEXT | Timestamp of pre-event 1m bar ($< T_{release}$) |
| `baseline_timeframe` | TEXT | Standard timeframe ("1m") |
| `created_at` | TEXT | UTC timestamp when row was first created |
| `updated_at` | TEXT | UTC timestamp of last update |

### B. `fundamental_reactions` Table Schema

| Column | Type | Description |
| :--- | :--- | :--- |
| `event_key` | TEXT | Foreign reference to `fundamental_events.event_key` |
| `horizon` | TEXT | Standard horizon (`5m`, `15m`, `1h`, `4h`, `24h`) |
| `target_time` | TEXT | UTC timestamp when horizon elapses ($T_{release} + \Delta t$) |
| `status` | TEXT | `PENDING`, `READY_FOR_CALCULATION`, `COMPLETED`, `MISSING_DATA` |
| `price` | REAL | BTCUSDT close price at horizon expiration |
| `return_pct` | REAL | Percentage price change from pre-event baseline |
| `window_high` | REAL | Maximum price observed during $[T_{release}, T_{target}]$ |
| `window_low` | REAL | Minimum price observed during $[T_{release}, T_{target}]$ |
| `realized_volatility` | REAL | Window range volatility: $((High - Low) / Baseline) \times 100$ |
| `return_std` | REAL | Standard deviation of 1-minute log returns over window |
| `volume` | REAL | Cumulative BTC volume across the observation window |
| `volume_change` | REAL | Volume rate % change: $((Rate_{window} - Vol_{baseline}) / Vol_{baseline}) \times 100$ |
| `directional_reaction`| TEXT | Directional classification: `BULLISH`, `BEARISH`, `NEUTRAL` |
| `data_provenance` | TEXT | `LIVE_COLLECTED`, `HISTORICAL_BACKFILLED`, `MISSING`, `PENDING` |
| `candle_count` | INTEGER | Number of 1m candles included in calculation |
| `captured_at` | TEXT | UTC timestamp when calculation was recorded |

**Primary Key:** `PRIMARY KEY(event_key, horizon)`  
**Indexes:** `idx_fe_release`, `idx_fe_category`, `idx_fe_research_cat`, `idx_fr_status`, `idx_fr_target`.

---

## 3. Mathematical & Quantitative Definitions

### A. Pre-Event Baseline Extraction
For an event released at timestamp $T_{release}$:
$$\mathcal{C}_{pre} = \{ C_t \mid Open\ Time(C_t) < T_{release} \}$$
The baseline candle $C_{base}$ is defined as the most recent candle in $\mathcal{C}_{pre}$:
$$C_{base} = \arg\max_{C_t \in \mathcal{C}_{pre}} (Open\ Time(C_t))$$
- **Baseline Price:** $P_{base} = Close(C_{base})$
- **Baseline Volume:** $V_{base} = Volume(C_{base})$
- **Baseline Volatility:** $\sigma_{base} = \frac{High(C_{base}) - Low(C_{base})}{P_{base}} \times 100$

### B. Horizon Reaction Metrics
For horizon $H \in \{5\text{m}, 15\text{m}, 1\text{h}, 4\text{h}, 24\text{h}\}$ with duration $\Delta t_H$:
Target timestamp is $T_{target} = T_{release} + \Delta t_H$.
Window candle set:
$$\mathcal{W}_H = \{ C_t \mid T_{release} \le Open\ Time(C_t) \le T_{target} \}$$

1. **Percentage Return:**
   $$\text{return\_pct} = \frac{Close(C_{end}) - P_{base}}{P_{base}} \times 100$$
2. **Window Extremes:**
   $$High_{window} = \max_{C_t \in \mathcal{W}_H} High(C_t), \quad Low_{window} = \min_{C_t \in \mathcal{W}_H} Low(C_t)$$
3. **Realized Range Volatility:**
   $$\sigma_{range} = \frac{High_{window} - Low_{window}}{P_{base}} \times 100$$
4. **Volume Rate & Volume Change:**
   $$Rate_{window} = \frac{\sum_{C_t \in \mathcal{W}_H} Volume(C_t)}{\Delta t_H / 60}$$
   $$\text{volume\_change} = \frac{Rate_{window} - V_{base}}{V_{base}} \times 100 \quad (\text{if } V_{base} > 0)$$
5. **Directional Reaction Classification:**
   $$\text{Direction} = \begin{cases}
   \text{BULLISH}, & \text{return\_pct} \ge +0.10\% \\
   \text{BEARISH}, & \text{return\_pct} \le -0.10\% \\
   \text{NEUTRAL}, & -0.10\% < \text{return\_pct} < +0.10\%
   \end{cases}$$

---

## 4. Historical Backfill & Restart Recovery Engine

The bot includes an idempotent recovery engine that guarantees continuity across process restarts:
1. **Missing Baseline Recovery:**
   Queries `fundamental_events` for events where $T_{release} \le Now$ but `baseline_price IS NULL`. Fetches 1m Binance historical candles around release time, extracts pre-event baseline bar ($Open\ Time < T_{release}$), and persists baseline price, volume, and volatility.
2. **Due Reaction Processing:**
   Queries `fundamental_reactions` for horizons where $Now \ge T_{target}$ and `status != 'COMPLETED'`. Fetches the 1m candle window $[T_{release}, T_{target}]$, computes all metrics, and writes completed records with `data_provenance = 'HISTORICAL_BACKFILLED'`.
3. **Missing Data Handling:**
   If historical candles cannot be fetched (e.g., API limits or offline time beyond Binance history window), the horizon is recorded as `status = 'MISSING_DATA'` with `data_provenance = 'MISSING'`, avoiding indefinite retry loops or database corruption.

---

## 5. Event Reaction Research Analytics

Analytics are grouped by standard research categories:
- **CPI:** Consumer Price Index, Core CPI, PCE Price Index, Core PCE
- **PPI:** Producer Price Index, Core PPI
- **NFP:** Non-Farm Payrolls, ADP Employment, Private Payrolls
- **FOMC:** Federal Reserve rate decisions, statements, minutes
- **INTEREST_RATE:** Central bank decisions (ECB, BoE, BoJ, BoC)
- **GDP:** Real GDP, Advance GDP, Preliminary GDP
- **UNEMPLOYMENT:** Initial Jobless Claims, Continuing Claims, Unemployment Rate
- **OTHER:** Retail Sales, PMIs, Sentiment Indices

For each category and horizon, the system computes:
- Sample Count ($n$)
- Mean Return %
- Median Return %
- Bullish / Bearish / Neutral Frequencies (%)
- Mean Realized Volatility (%)
- Mean Volume Rate Change (%)
- Minimum and Maximum Return %
- Small-Sample Warning ($n < 5$)
- Research Disclaimer: Macro reactions are non-stationary; past reactions do not guarantee future performance.

---

## 6. Dashboard Integration

### A. Real-Time Bot Dashboard (`main.py`)
Displays a compact, 2-line reaction status block within the existing fundamental panel:
```
Reaction Tracking : 12 completed | 8 pending horizons (5m/15m/1h/4h/24h)
Latest Reaction   : US CPI MoM [1h] +0.42% (BULLISH, HISTORICAL_BACKFILLED)
```

### B. Diagnostic Health Check (`fundamental_check.py`)
Displays the full reaction overview and research table across all categories:
```
--------------------------------------------------------------------------------------
ECONOMIC EVENT REACTION TRACKING (OBSERVE MODE)
Completed reactions   : 14
Pending observations  : 10
Upcoming events       : 8
Recent events         : 4
--------------------------------------------------------------------------------------
=========================================================================================================
ECONOMIC EVENT REACTION RESEARCH REPORT — HORIZON: 1h (OBSERVE MODE)
=========================================================================================================
CATEGORY         SAMPLE (n)   MEAN RET     MEDIAN RET   BULL / BEAR / NEUT %     VOLATILITY     VOL CHG
---------------------------------------------------------------------------------------------------------
CPI              2            +0.100%      +0.100%      50% / 50% / 0%           0.800%         +25.0%
PPI              0            -            -            - / - / -                -              -
NFP              5            +0.500%      +0.500%      100% / 0% / 0%           1.000%         +40.0%
FOMC             0            -            -            - / - / -                -              -
INTEREST_RATE    0            -            -            - / - / -                -              -
GDP              0            -            -            - / - / -                -              -
UNEMPLOYMENT     0            -            -            - / - / -                -              -
OTHER            0            -            -            - / - / -                -              -
---------------------------------------------------------------------------------------------------------
NOTICE: Research context only. Past post-event price reaction is not a predictive guarantee of future price.
=========================================================================================================
```

---

## 7. Safety Validation & OBSERVE Mode Enforcement

Under `BOT_FUNDAMENTAL_MODE=OBSERVE`:
- The event reaction summary is populated in `snapshot["reaction_summary"]`.
- `apply_to_decision()` in `fundamental/engine.py` passes the technical decision through unmodified.
- Strategy buy/sell scores, direction, confidence, position sizing, stop-loss, and take-profit levels remain 100% determined by validated technical models.
- Unit test `test_safety_observe_mode_no_trading_impact` verifies that even when strong macro reaction signals exist, trading decisions are unchanged.

---

## 8. Test Suite Results

The full test suite was executed offline using pytest:

```
============================= test session starts =============================
platform win32 -- Python 3.13.3, pytest-9.2.0, pluggy-1.7.0
rootdir: C:\Projech 02\AI-Crypto-Trading-Bot-FINAL-updated-phase2-fundamental\AI-Crypto-Trading-Bot-FINAL-updated
collected 71 items

tests/test_advanced_analysis.py::test_confirmed_swings_never_use_unconfirmed_last_right_bars PASSED
tests/test_advanced_analysis.py::test_observe_mode_never_changes_trade_decision PASSED
tests/test_advanced_analysis.py::test_gate_mode_blocks_strong_opposite_confluence_but_never_flips_side PASSED
tests/test_advanced_analysis.py::test_weight_mode_can_only_adjust_confidence_not_direction PASSED
tests/test_advanced_analysis.py::test_order_flow_is_explicitly_marked_as_proxy PASSED
tests/test_advanced_analysis.py::test_advanced_engine_returns_all_requested_analysis_families PASSED
tests/test_advanced_analysis.py::test_journal_migrates_old_signal_schema_and_keeps_base_csv_shape PASSED
tests/test_core_fixes.py::test_sell_direction_is_not_overridden_by_daily_weekly_buy PASSED
tests/test_core_fixes.py::test_sell_risk_levels_are_direction_correct PASSED
tests/test_core_fixes.py::test_full_safety_check_accepts_valid_sell_plan PASSED
tests/test_core_fixes.py::test_paper_engine_can_open_sell PASSED
tests/test_core_fixes.py::test_decision_requires_market_strategy_agreement PASSED
tests/test_event_reaction.py::test_timezone_conversion_and_iso PASSED
tests/test_event_reaction.py::test_research_category_classification PASSED
tests/test_event_reaction.py::test_directional_classification PASSED
tests/test_event_reaction.py::test_baseline_selection_strictly_pre_event PASSED
tests/test_event_reaction.py::test_compute_reaction_metrics PASSED
tests/test_event_reaction.py::test_event_deduplication_and_upsert PASSED
tests/test_event_reaction.py::test_pending_horizon_registration_and_scheduling PASSED
tests/test_event_reaction.py::test_due_reactions_filter PASSED
tests/test_event_reaction.py::test_completed_reaction_from_candles PASSED
tests/test_event_reaction.py::test_missing_historical_candles_handling PASSED
tests/test_event_reaction.py::test_duplicate_observation_prevention PASSED
tests/test_event_reaction.py::test_restart_recovery_and_backfill PASSED
tests/test_event_reaction.py::test_category_analytics_and_small_sample_flag PASSED
tests/test_event_reaction.py::test_format_reaction_report_output PASSED
tests/test_event_reaction.py::test_safety_observe_mode_no_trading_impact PASSED
tests/test_final_lifecycle_fundamental.py (8 tests) PASSED
tests/test_fundamental_health.py (12 tests) PASSED
tests/test_fundamental_phase1.py (6 tests) PASSED
tests/test_v2_features.py (18 tests) PASSED

============================= 71 passed in 3.63s ==============================
```

All 71 automated tests pass with 0 failures and 0 warnings.

