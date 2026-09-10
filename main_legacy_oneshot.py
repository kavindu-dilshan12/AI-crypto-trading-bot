import pandas as pd

from collector.database import load_candles
from collector.live_collector import update_all_timeframes

from indicators.engine import calculate_all
from strategy.engine import analyze as strategy_analyze
from decision_engine.engine import make_decision

from risk_management.risk_manager import analyze as risk_analyze

from execution.safety import can_execute

from paper_trading.engine import PaperTradingEngine

from api.market_data import get_live_price


# ==========================================================
# CONFIGURATION
# ==========================================================

DATA_TIMEFRAMES = [
    "1m",
    "5m",
    "15m",
    "30m",
    "1h",
    "2h",
    "4h",
    "1d",
    "1w",
    "1M",
]


# ----------------------------------------------------------
# Strategy-supported timeframes
# ----------------------------------------------------------

STRATEGY_TIMEFRAMES = [
    "5m",
    "15m",
    "30m",
    "1h",
    "2h",
    "4h",
    "1d",
    "1w",
    "1M",
]


CANDLE_LIMIT = 300

PRIMARY_TIMEFRAME = "1h"

INITIAL_PAPER_BALANCE = 10000.0

SYMBOL = "BTCUSDT"

# 1h candle can naturally be up to about 1 hour old.
# Allow 2 hours as a safety window.
PRIMARY_MAX_AGE_SECONDS = 7200


# ==========================================================
# HEADER
# ==========================================================

print("=" * 60)
print("🚀 AI CRYPTO TRADING BOT")
print("=" * 60)


# ==========================================================
# PAPER TRADING ENGINE
# ==========================================================

paper = PaperTradingEngine(
    initial_balance=INITIAL_PAPER_BALANCE
)


# ==========================================================
# REFRESH LIVE MARKET DATA
# ==========================================================

print()
print("=" * 60)
print("📡 REFRESHING LIVE MARKET DATA")
print("=" * 60)


try:

    update_all_timeframes()

    print()
    print(
        "✅ Database updated with latest Binance candles."
    )

except Exception as e:

    print()
    print(
        f"⚠️ Market data refresh failed: {e}"
    )

    print(
        "⚠️ Existing database data will be used."
    )


# ==========================================================
# LOAD MULTI-TIMEFRAME DATA
# ==========================================================

print()
print("=" * 60)
print("📊 LOADING MULTI-TIMEFRAME DATA")
print("=" * 60)


mtf_data = {}


for timeframe in DATA_TIMEFRAMES:

    try:

        print()
        print(
            f"📥 Loading {timeframe} candles..."
        )

        df = load_candles(
            timeframe=timeframe,
            limit=CANDLE_LIMIT
        )

        if df is None or df.empty:

            print(
                f"⚠️ No data available [{timeframe}]"
            )

            continue

        print(
            f"✅ Loaded {len(df)} candles "
            f"[{timeframe}]"
        )

        # --------------------------------------------------
        # Calculate indicators
        # --------------------------------------------------

        df = calculate_all(df)

        if df is None or df.empty:

            print(
                f"⚠️ Indicator calculation returned "
                f"empty data [{timeframe}]"
            )

            continue

        mtf_data[timeframe] = df

        last = df.iloc[-1]

        print(
            f"   Latest : "
            f"{last.get('Open Time', 'N/A')}"
        )

        print(
            f"   Close  : "
            f"{last.get('Close', 'N/A')}"
        )

    except Exception as e:

        print(
            f"❌ Error loading "
            f"{timeframe}: {e}"
        )


# ==========================================================
# DATA SAFETY CHECK
# ==========================================================

if not mtf_data:

    print()
    print("❌ No timeframe data available.")
    print("❌ BOT STOPPED")

    raise SystemExit(1)


print()
print("=" * 60)
print("✅ MULTI-TIMEFRAME DATA READY")
print("=" * 60)

print(
    "Loaded Timeframes : "
    + ", ".join(mtf_data.keys())
)


# ==========================================================
# PRIMARY TIMEFRAME SAFETY
# ==========================================================

if PRIMARY_TIMEFRAME not in mtf_data:

    print()
    print(
        f"❌ Primary timeframe "
        f"[{PRIMARY_TIMEFRAME}] is not available."
    )

    print(
        "❌ BOT STOPPED"
    )

    raise SystemExit(1)


# ==========================================================
# DATA FRESHNESS CHECK
# ==========================================================

print()
print("=" * 60)
print("🕐 DATA FRESHNESS CHECK")
print("=" * 60)


primary_data_fresh = True

try:

    latest_primary_time = pd.Timestamp(
        mtf_data[
            PRIMARY_TIMEFRAME
        ].iloc[-1]["Open Time"]
    )

    current_time = pd.Timestamp.now(
        tz="UTC"
    )

    # ------------------------------------------------------
    # Convert database timestamp to UTC-aware timestamp
    # ------------------------------------------------------

    if latest_primary_time.tzinfo is None:

        latest_primary_time = (
            latest_primary_time
            .tz_localize("UTC")
        )

    else:

        latest_primary_time = (
            latest_primary_time
            .tz_convert("UTC")
        )

    data_age = (
        current_time
        - latest_primary_time
    )

    print(
        f"Primary Timeframe : "
        f"{PRIMARY_TIMEFRAME}"
    )

    print(
        f"Latest Candle     : "
        f"{latest_primary_time}"
    )

    print(
        f"Data Age          : "
        f"{data_age}"
    )

    if (
        data_age.total_seconds()
        > PRIMARY_MAX_AGE_SECONDS
    ):

        primary_data_fresh = False

        print()
        print(
            "⚠️ WARNING: Primary timeframe "
            "data is older than 2 hours."
        )

        print(
            "⚠️ Market analysis may be stale."
        )

    else:

        print(
            "✅ Primary timeframe data is fresh."
        )

except Exception as e:

    primary_data_fresh = False

    print(
        f"⚠️ Freshness check error: {e}"
    )


# ==========================================================
# LIVE BINANCE PRICE
# ==========================================================

print()
print("=" * 60)
print("📡 LIVE BTC PRICE")
print("=" * 60)


live_price = None


try:

    # ------------------------------------------------------
    # Market price now comes through api.market_data.
    # No direct Binance client access from main.py.
    # ------------------------------------------------------

    live_price = get_live_price(
        SYMBOL
    )

    print(
        f"Symbol     : {SYMBOL}"
    )

    print(
        f"Live Price : {live_price}"
    )

except Exception as e:

    print(
        f"❌ Unable to get live price: {e}"
    )

    # ------------------------------------------------------
    # Fallback to database
    # ------------------------------------------------------

    try:

        live_price = float(
            mtf_data[
                PRIMARY_TIMEFRAME
            ].iloc[-1]["Close"]
        )

        print(
            f"⚠️ Using database price: "
            f"{live_price}"
        )

    except Exception as fallback_error:

        print(
            f"❌ Price fallback failed: "
            f"{fallback_error}"
        )

        print(
            "❌ BOT STOPPED"
        )

        raise SystemExit(1)


# ==========================================================
# MULTI-TIMEFRAME STRATEGY
# ==========================================================

print()
print("=" * 60)
print("🧠 MULTI-TIMEFRAME STRATEGY")
print("=" * 60)


try:

    strategy = strategy_analyze(
        mtf_data
    )

except Exception as e:

    print()
    print(
        f"❌ Strategy Engine Error: {e}"
    )

    raise SystemExit(1)


# ==========================================================
# STRATEGY VALUES
# ==========================================================

buy_score = float(
    strategy.get(
        "buy_score",
        strategy.get(
            "buy",
            0.0
        )
    )
)


sell_score = float(
    strategy.get(
        "sell_score",
        strategy.get(
            "sell",
            0.0
        )
    )
)


strategy_confidence = float(
    strategy.get(
        "confidence",
        0.0
    )
)


strategy_signal = strategy.get(
    "signal",
    "HOLD"
)


# ==========================================================
# STRATEGY TIMEFRAME REPORT
# ==========================================================

print()
print("-" * 60)


timeframe_results = strategy.get(
    "timeframes",
    {}
)


market_buy_confirmations = 0
market_sell_confirmations = 0


for timeframe in STRATEGY_TIMEFRAMES:

    result = timeframe_results.get(
        timeframe
    )

    if not result:
        continue

    signal = result.get(
        "signal",
        "HOLD"
    )

    # ------------------------------------------------------
    # strategy.engine uses "buy" and "sell"
    # ------------------------------------------------------

    tf_buy = float(
        result.get(
            "buy",
            result.get(
                "buy_score",
                0.0
            )
        )
    )

    tf_sell = float(
        result.get(
            "sell",
            result.get(
                "sell_score",
                0.0
            )
        )
    )

    confidence = float(
        result.get(
            "confidence",
            0.0
        )
    )

    if signal == "BUY":

        market_buy_confirmations += 1

    elif signal == "SELL":

        market_sell_confirmations += 1

    print(
        f"{timeframe:>3} : "
        f"{signal:<4} | "
        f"BUY {tf_buy:>7.2f} | "
        f"SELL {tf_sell:>7.2f} | "
        f"Confidence {confidence:>6.2f}%"
    )


print("-" * 60)


print(
    f"BUY Score  : "
    f"{buy_score:.2f}"
)

print(
    f"SELL Score : "
    f"{sell_score:.2f}"
)

print(
    f"Confidence : "
    f"{strategy_confidence:.2f}%"
)

print(
    f"FINAL      : "
    f"{strategy_signal}"
)

print(
    f"Market BUY confirmations  : "
    f"{market_buy_confirmations}"
)

print(
    f"Market SELL confirmations : "
    f"{market_sell_confirmations}"
)


# ==========================================================
# 1m MARKET DATA REPORT
# ==========================================================

if "1m" in mtf_data:

    one_minute_last = (
        mtf_data["1m"].iloc[-1]
    )

    print()
    print(
        "1m Data Loaded : YES"
    )

    print(
        f"1m Latest      : "
        f"{one_minute_last.get('Open Time')}"
    )

    print(
        f"1m Close       : "
        f"{one_minute_last.get('Close')}"
    )

    print(
        "ℹ️ 1m is loaded for market data "
        "but is not currently used by "
        "strategy.engine."
    )


# ==========================================================
# PRIMARY MARKET ANALYSIS
# ==========================================================

print()
print("=" * 60)
print("📊 MARKET ANALYSIS")
print("=" * 60)


market_df = mtf_data[
    PRIMARY_TIMEFRAME
]

primary_used = PRIMARY_TIMEFRAME

last = market_df.iloc[-1]


# ==========================================================
# SAFE FLOAT
# ==========================================================

def safe_float(
    row,
    column,
    default=0.0
):

    try:

        value = row[column]

        if value is None:

            return default

        value = float(value)

        if pd.isna(value):

            return default

        return value

    except (
        KeyError,
        TypeError,
        ValueError
    ):

        return default


# ==========================================================
# MARKET VALUES
# ==========================================================

close = safe_float(
    last,
    "Close",
    live_price
)

ema20 = safe_float(
    last,
    "EMA20"
)

ema50 = safe_float(
    last,
    "EMA50"
)

rsi = safe_float(
    last,
    "RSI"
)

macd = safe_float(
    last,
    "MACD"
)

macd_signal = safe_float(
    last,
    "MACD_SIGNAL"
)

adx = safe_float(
    last,
    "ADX"
)

atr = safe_float(
    last,
    "ATR"
)


# ==========================================================
# MARKET SCORE
# ==========================================================

market_score = 0.0


# ----------------------------------------------------------
# EMA TREND
# ----------------------------------------------------------

if ema20 > ema50:

    market_score += 60

elif ema20 < ema50:

    market_score -= 60


# ----------------------------------------------------------
# MACD MOMENTUM
# ----------------------------------------------------------

if macd > macd_signal:

    market_score += 40

elif macd < macd_signal:

    market_score -= 40


# ----------------------------------------------------------
# RSI
# ----------------------------------------------------------

if rsi > 55:

    market_score += 30

elif rsi < 45:

    market_score -= 30


# ----------------------------------------------------------
# ADX
# ----------------------------------------------------------

if adx >= 25:

    if market_score > 0:

        market_score += 20

    elif market_score < 0:

        market_score -= 20


# ==========================================================
# MARKET SIGNAL
# ==========================================================

if market_score >= 100:

    market_signal = "STRONG BUY"

elif market_score >= 50:

    market_signal = "BUY"

elif market_score <= -100:

    market_signal = "STRONG SELL"

elif market_score <= -50:

    market_signal = "SELL"

else:

    market_signal = "HOLD"


# ==========================================================
# MARKET REPORT
# ==========================================================

print(
    f"Primary Timeframe : "
    f"{primary_used}"
)

print(
    f"Live Price        : "
    f"{live_price}"
)

print(
    f"Close             : "
    f"{close}"
)

print(
    f"EMA20             : "
    f"{ema20}"
)

print(
    f"EMA50             : "
    f"{ema50}"
)

print(
    f"RSI               : "
    f"{rsi}"
)

print(
    f"MACD              : "
    f"{macd}"
)

print(
    f"MACD Signal       : "
    f"{macd_signal}"
)

print(
    f"ADX               : "
    f"{adx}"
)

print(
    f"ATR               : "
    f"{atr}"
)

print(
    f"Market Score      : "
    f"{market_score}"
)

print(
    f"Market Signal     : "
    f"{market_signal}"
)


# ==========================================================
# MARKET RESULT
# ==========================================================

market_result = {

    "signal": market_signal,

    "total": market_score,

    "trend": market_score,

    "momentum": market_score,

    "confidence": 0.0,

}


# ==========================================================
# FINAL DECISION ENGINE
# ==========================================================

print()
print("=" * 60)
print("🎯 FINAL DECISION ENGINE")
print("=" * 60)


try:

    decision = make_decision(
        market_result,
        strategy
    )

except Exception as e:

    print()
    print(
        f"❌ Decision Engine Error: {e}"
    )

    raise SystemExit(1)


# ==========================================================
# DECISION VALUES
# ==========================================================

final_signal = decision.get(
    "signal",
    "HOLD"
)


try:

    final_confidence = float(
        decision.get(
            "confidence",
            0.0
        )
    )

except (
    TypeError,
    ValueError
):

    final_confidence = 0.0


reason = decision.get(
    "reason",
    "No reason provided."
)


decision_market_signal = decision.get(
    "market_signal",
    market_signal
)


decision_strategy_signal = decision.get(
    "strategy_signal",
    strategy_signal
)


decision_market_score = decision.get(
    "market_score",
    market_score
)


decision_buy_score = decision.get(
    "buy_score",
    buy_score
)


decision_sell_score = decision.get(
    "sell_score",
    sell_score
)


# ==========================================================
# DECISION REPORT
# ==========================================================

print(
    f"Market Signal   : "
    f"{decision_market_signal}"
)

print(
    f"Strategy Signal : "
    f"{decision_strategy_signal}"
)

print(
    f"Market Score    : "
    f"{decision_market_score}"
)

print(
    f"BUY Score       : "
    f"{decision_buy_score}"
)

print(
    f"SELL Score      : "
    f"{decision_sell_score}"
)

print(
    f"Confidence      : "
    f"{final_confidence:.2f}%"
)

print(
    f"FINAL SIGNAL    : "
    f"{final_signal}"
)

print(
    f"Reason          : "
    f"{reason}"
)

print("=" * 60)


# ==========================================================
# PAPER ACCOUNT
# ==========================================================

paper_balance = float(
    paper.get_balance()
)


print()
print("=" * 60)
print("💰 PAPER ACCOUNT")
print("=" * 60)


print(
    f"Initial Balance : "
    f"{INITIAL_PAPER_BALANCE:.2f} USDT"
)

print(
    f"Current Balance : "
    f"{paper_balance:.2f} USDT"
)

print(
    f"Open Position   : "
    f"{paper.has_open_position()}"
)


# ==========================================================
# RISK MANAGEMENT
# ==========================================================

risk_result = None


if final_signal in (
    "BUY",
    "SELL"
):

    print()
    print("=" * 60)
    print("🛡️ RISK MANAGEMENT")
    print("=" * 60)

    try:

        risk_result = risk_analyze(
            paper_balance,
            live_price,
            signal=final_signal
        )

    except Exception as e:

        print(
            f"❌ Risk Management Error: "
            f"{e}"
        )

        risk_result = None


# ==========================================================
# RISK VALUES
# ==========================================================

if risk_result is not None:

    entry_price = float(
        risk_result.get(
            "entry",
            live_price
        )
    )

    stop_loss = float(
        risk_result.get(
            "stop_loss",
            0.0
        )
    )

    take_profit = float(
        risk_result.get(
            "take_profit",
            0.0
        )
    )

    position_size = float(
        risk_result.get(
            "position_size",
            0.0
        )
    )

    risk_reward = float(
        risk_result.get(
            "risk_reward",
            0.0
        )
    )

    print(
        f"Entry Price    : "
        f"{entry_price}"
    )

    print(
        f"Stop Loss      : "
        f"{stop_loss}"
    )

    print(
        f"Take Profit    : "
        f"{take_profit}"
    )

    print(
        f"Position Size  : "
        f"{position_size}"
    )

    print(
        f"Risk/Reward    : "
        f"{risk_reward}"
    )

else:

    entry_price = live_price

    stop_loss = 0.0

    take_profit = 0.0

    position_size = 0.0

    risk_reward = 0.0

    print(
        "Risk calculation skipped."
    )


# ==========================================================
# EXECUTION SAFETY
# ==========================================================

print()
print("=" * 60)
print("🛡️ EXECUTION SAFETY")
print("=" * 60)


execution_allowed = False

execution_reason = (
    "Execution blocked."
)


# ----------------------------------------------------------
# Existing position protection
# ----------------------------------------------------------

if paper.has_open_position():

    execution_allowed = False

    execution_reason = (
        "Existing paper position "
        "is already open."
    )


elif not primary_data_fresh:

    execution_allowed = False

    execution_reason = (
        "Primary timeframe data is stale."
    )


elif final_signal == "HOLD":

    execution_allowed = False

    execution_reason = (
        "Final signal is HOLD."
    )


elif risk_result is None:

    execution_allowed = False

    execution_reason = (
        "Risk management unavailable."
    )


else:

    try:

        safety_result = can_execute(

            signal=final_signal,

            confidence=final_confidence,

            entry_price=entry_price,

            stop_loss=stop_loss,

            take_profit=take_profit,

            position_size=position_size,

            risk_reward=risk_reward,

            balance=paper_balance

        )

        if isinstance(
            safety_result,
            tuple
        ):

            execution_allowed = bool(
                safety_result[0]
            )

            execution_reason = str(
                safety_result[1]
            )

        elif isinstance(
            safety_result,
            dict
        ):

            execution_allowed = bool(
                safety_result.get(
                    "allowed",
                    False
                )
            )

            execution_reason = str(
                safety_result.get(
                    "reason",
                    "Safety check completed."
                )
            )

        else:

            execution_allowed = bool(
                safety_result
            )

            execution_reason = (
                "Safety check completed."
            )

    except TypeError:

        # --------------------------------------------------
        # Compatibility with old safety.py
        # --------------------------------------------------

        try:

            safety_result = can_execute(
                final_signal,
                final_confidence
            )

            if isinstance(
                safety_result,
                tuple
            ):

                execution_allowed = bool(
                    safety_result[0]
                )

                execution_reason = str(
                    safety_result[1]
                )

            elif isinstance(
                safety_result,
                dict
            ):

                execution_allowed = bool(
                    safety_result.get(
                        "allowed",
                        False
                    )
                )

                execution_reason = str(
                    safety_result.get(
                        "reason",
                        "Safety check completed."
                    )
                )

            else:

                execution_allowed = bool(
                    safety_result
                )

                execution_reason = (
                    "Safety check completed."
                )

        except Exception as e:

            execution_allowed = False

            execution_reason = (
                f"Execution safety error: {e}"
            )

    except Exception as e:

        execution_allowed = False

        execution_reason = (
            f"Execution safety error: {e}"
        )


print(
    f"Allowed    : "
    f"{execution_allowed}"
)

print(
    f"Signal     : "
    f"{final_signal}"
)

print(
    f"Reason     : "
    f"{execution_reason}"
)


# ==========================================================
# PAPER TRADING
# ==========================================================

print()
print("=" * 60)
print("📄 PAPER TRADING")
print("=" * 60)


paper_result = None


# ==========================================================
# EXISTING POSITION
# ==========================================================

if paper.has_open_position():

    print(
        "⚠️ Existing paper position detected."
    )

    position = paper.get_open_position()

    print(
        f"Trade ID       : "
        f"{position['trade_id']}"
    )

    print(
        f"Signal         : "
        f"{position['signal']}"
    )

    print(
        f"Entry          : "
        f"{position['entry_price']}"
    )

    print(
        f"Stop Loss      : "
        f"{position['stop_loss']}"
    )

    print(
        f"Take Profit    : "
        f"{position['take_profit']}"
    )

    print(
        f"Position Size  : "
        f"{position['position_size']}"
    )


# ==========================================================
# OPEN NEW PAPER TRADE
# ==========================================================

elif (
    execution_allowed
    and final_signal in (
        "BUY",
        "SELL"
    )
    and risk_result is not None
):

    print(
        f"📥 Opening PAPER "
        f"{final_signal}..."
    )

    paper_result = paper.open_trade(

        signal=final_signal,

        entry_price=entry_price,

        stop_loss=stop_loss,

        take_profit=take_profit,

        position_size=position_size,

        confidence=final_confidence,

        risk_reward=risk_reward,

        timeframe=primary_used

    )

    print(
        f"Success : "
        f"{paper_result.get('success')}"
    )

    print(
        f"Reason  : "
        f"{paper_result.get('reason')}"
    )

    if paper_result.get(
        "success"
    ):

        position = paper_result[
            "position"
        ]

        print()
        print(
            f"Trade ID       : "
            f"{position['trade_id']}"
        )

        print(
            f"Signal         : "
            f"{position['signal']}"
        )

        print(
            f"Entry          : "
            f"{position['entry_price']}"
        )

        print(
            f"Stop Loss      : "
            f"{position['stop_loss']}"
        )

        print(
            f"Take Profit    : "
            f"{position['take_profit']}"
        )

        print(
            f"Position Size  : "
            f"{position['position_size']}"
        )


# ==========================================================
# NO NEW TRADE
# ==========================================================

else:

    print(
        "🟡 No new paper trade opened."
    )

    print(
        f"Reason : "
        f"{execution_reason}"
    )


# ==========================================================
# PAPER POSITION MONITOR
# ==========================================================

if paper.has_open_position():

    print()
    print("=" * 60)
    print("📈 PAPER POSITION MONITOR")
    print("=" * 60)

    update = paper.update_price(
        live_price
    )

    print(
        f"Status        : "
        f"{update.get('status')}"
    )

    print(
        f"Reason        : "
        f"{update.get('reason')}"
    )

    print(
        f"Current Price : "
        f"{update.get('current_price', live_price)}"
    )

    print(
        f"P&L           : "
        f"{update.get('pnl', 0.0):.8f} USDT"
    )

    if update.get(
        "status"
    ) == "CLOSED":

        print(
            f"Close Reason  : "
            f"{update.get('reason')}"
        )

        balance_value = update.get(
            "balance"
        )

        if balance_value is not None:

            print(
                f"Balance       : "
                f"{float(balance_value):.8f} USDT"
            )

else:

    print()
    print(
        "ℹ️ No open paper position "
        "to monitor."
    )


# ==========================================================
# PAPER STATISTICS
# ==========================================================

print()
print("=" * 60)
print("📊 PAPER TRADING STATISTICS")
print("=" * 60)


stats = paper.get_statistics()


print(
    f"Initial Balance : "
    f"{stats.get('initial_balance', 0.0)}"
)

print(
    f"Current Balance : "
    f"{stats.get('current_balance', 0.0)}"
)

print(
    f"Total Trades    : "
    f"{stats.get('total_trades', 0)}"
)

print(
    f"Wins            : "
    f"{stats.get('wins', 0)}"
)

print(
    f"Losses          : "
    f"{stats.get('losses', 0)}"
)

print(
    f"Win Rate        : "
    f"{stats.get('win_rate', 0.0)}%"
)

print(
    f"Total Profit    : "
    f"{stats.get('total_profit', 0.0)}"
)

print(
    f"Open Position   : "
    f"{stats.get('open_position', False)}"
)


# ==========================================================
# FINAL BOT REPORT
# ==========================================================

print()
print("=" * 60)
print("🤖 FINAL BOT REPORT")
print("=" * 60)


print(
    f"Symbol          : "
    f"{SYMBOL}"
)

print(
    f"Primary TF      : "
    f"{primary_used}"
)

print(
    f"Live Price      : "
    f"{live_price}"
)

print(
    f"Market Signal   : "
    f"{market_signal}"
)

print(
    f"Strategy Signal : "
    f"{strategy_signal}"
)

print(
    f"Final Signal    : "
    f"{final_signal}"
)

print(
    f"Confidence      : "
    f"{final_confidence:.2f}%"
)

print(
    f"Market Score    : "
    f"{market_score}"
)

print(
    f"BUY Score       : "
    f"{buy_score:.2f}"
)

print(
    f"SELL Score      : "
    f"{sell_score:.2f}"
)

print(
    f"BUY Confirmations  : "
    f"{market_buy_confirmations}"
)

print(
    f"SELL Confirmations : "
    f"{market_sell_confirmations}"
)

print(
    f"Execution       : "
    f"{'🟢 ALLOWED' if execution_allowed else '🔴 BLOCKED'}"
)

print(
    f"Paper Balance   : "
    f"{paper.get_balance():.8f} USDT"
)


# ==========================================================
# ORDER / RISK REPORT
# ==========================================================

if risk_result is not None:

    print()
    print("ORDER / RISK")

    print(
        f"Entry           : "
        f"{entry_price}"
    )

    print(
        f"Stop Loss       : "
        f"{stop_loss}"
    )

    print(
        f"Take Profit     : "
        f"{take_profit}"
    )

    print(
        f"Position Size   : "
        f"{position_size}"
    )

    print(
        f"Risk/Reward     : "
        f"{risk_reward}"
    )

else:

    print()
    print(
        "ORDER / RISK    : "
        "Not applicable"
    )


# ==========================================================
# OPEN PAPER ORDER
# ==========================================================

if paper.has_open_position():

    position = paper.get_open_position()

    print()
    print("OPEN PAPER ORDER")

    print(
        f"Trade ID        : "
        f"{position['trade_id']}"
    )

    print(
        f"Side            : "
        f"{position['signal']}"
    )

    print(
        f"Entry           : "
        f"{position['entry_price']}"
    )

    print(
        f"Current Price   : "
        f"{position['current_price']}"
    )

    print(
        f"Stop Loss       : "
        f"{position['stop_loss']}"
    )

    print(
        f"Take Profit     : "
        f"{position['take_profit']}"
    )

    print(
        f"Unrealized P&L  : "
        f"{position['unrealized_pnl']:.8f} USDT"
    )

else:

    print()
    print(
        "OPEN PAPER ORDER: None"
    )


# ==========================================================
# FINAL REASON
# ==========================================================

print()

print(
    f"Reason          : "
    f"{reason}"
)

print("=" * 60)

print(
    "✅ BOT RUN COMPLETE"
)

print("=" * 60)