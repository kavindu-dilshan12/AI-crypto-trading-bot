from datetime import datetime, timezone, timedelta
import pandas as pd

from decision_engine.engine import make_decision
from execution.safety import can_execute
from indicators.engine import get_expected_completed_candle_bounds
from paper_trading.engine import PaperTradingEngine
from risk_management.risk_manager import analyze as risk_analyze
from strategy.engine import analyze as strategy_analyze


def _step_back(dt: datetime, tf: str) -> datetime:
    if tf == "1m": return dt - timedelta(minutes=1)
    if tf == "5m": return dt - timedelta(minutes=5)
    if tf == "15m": return dt - timedelta(minutes=15)
    if tf == "30m": return dt - timedelta(minutes=30)
    if tf == "1h": return dt - timedelta(hours=1)
    if tf == "2h": return dt - timedelta(hours=2)
    if tf == "4h": return dt - timedelta(hours=4)
    if tf == "1d": return dt - timedelta(days=1)
    if tf == "1w": return dt - timedelta(days=7)
    if tf == "1M":
        year = dt.year
        month = dt.month - 1
        if month < 1:
            month = 12
            year -= 1
        return datetime(year, month, 1, 0, 0, 0, tzinfo=timezone.utc)
    return dt - timedelta(hours=1)


def _frame(side, tf="1h", eval_now=datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc)):
    if side == "BUY":
        base_rows = [
            {"Close": 100, "EMA20": 99, "EMA50": 98, "RSI": 60, "MACD": 2, "MACD_SIGNAL": 1, "MACD_HIST": 1, "BBM": 99, "ADX": 30},
            {"Close": 102, "EMA20": 100, "EMA50": 98.5, "RSI": 62, "MACD": 2.5, "MACD_SIGNAL": 1.2, "MACD_HIST": 1.3, "BBM": 100, "ADX": 30},
        ]
    elif side == "SELL":
        base_rows = [
            {"Close": 100, "EMA20": 101, "EMA50": 102, "RSI": 40, "MACD": -2, "MACD_SIGNAL": -1, "MACD_HIST": -1, "BBM": 101, "ADX": 30},
            {"Close": 98, "EMA20": 100, "EMA50": 101.5, "RSI": 38, "MACD": -2.5, "MACD_SIGNAL": -1.2, "MACD_HIST": -1.3, "BBM": 100, "ADX": 30},
        ]
    else:
        base_rows = [
            {"Close": 100, "EMA20": 100, "EMA50": 100, "RSI": 50, "MACD": 0, "MACD_SIGNAL": 0, "MACD_HIST": 0, "BBM": 100, "ADX": 15},
            {"Close": 100, "EMA20": 100, "EMA50": 100, "RSI": 50, "MACD": 0, "MACD_SIGNAL": 0, "MACD_HIST": 0, "BBM": 100, "ADX": 15},
        ]
    bounds = get_expected_completed_candle_bounds(tf, eval_now)
    last_open = bounds["expected_open"]
    opens = [last_open]
    for _ in range(50):
        opens.append(_step_back(opens[-1], tf))
    opens.reverse()

    rows = []
    for i in range(50):
        r = dict(base_rows[0])
        r["Open Time"] = opens[i]
        rows.append(r)
    r_last = dict(base_rows[1])
    r_last["Open Time"] = opens[-1]
    rows.append(r_last)
    return pd.DataFrame(rows)


def test_sell_direction_is_not_overridden_by_daily_weekly_buy():
    eval_now = datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc)
    data = {tf: _frame("SELL", tf=tf, eval_now=eval_now) for tf in ["1m", "5m", "15m", "30m", "1h", "2h", "4h"]}
    data.update({
        "1d": _frame("BUY", tf="1d", eval_now=eval_now),
        "1w": _frame("BUY", tf="1w", eval_now=eval_now),
        "1M": _frame("HOLD", tf="1M", eval_now=eval_now),
    })
    result = strategy_analyze(data, now_dt=eval_now)
    assert result["signal"] == "SELL"


def test_sell_risk_levels_are_direction_correct():
    plan = risk_analyze(10000, 77393.99, signal="SELL")
    assert plan["take_profit"] < plan["entry"] < plan["stop_loss"]


def test_full_safety_check_accepts_valid_sell_plan():
    plan = risk_analyze(10000, 77393.99, signal="SELL")
    allowed, _ = can_execute(
        signal="SELL",
        confidence=100,
        entry_price=plan["entry"],
        stop_loss=plan["stop_loss"],
        take_profit=plan["take_profit"],
        position_size=plan["position_size"],
        risk_reward=plan["risk_reward"],
        balance=10000,
    )
    assert allowed


def test_paper_engine_can_open_sell():
    plan = risk_analyze(10000, 77393.99, signal="SELL")
    paper = PaperTradingEngine(10000)
    result = paper.open_trade(
        "SELL",
        plan["entry"],
        plan["stop_loss"],
        plan["take_profit"],
        plan["position_size"],
        100,
        plan["risk_reward"],
    )
    assert result["success"]


def test_decision_requires_market_strategy_agreement():
    strategy = {"signal": "SELL", "confidence": 90, "buy_score": 100, "sell_score": 300}
    decision = make_decision({"signal": "BUY", "total": 100}, strategy)
    assert decision["signal"] == "HOLD"
