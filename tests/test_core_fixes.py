import pandas as pd

from decision_engine.engine import make_decision
from execution.safety import can_execute
from paper_trading.engine import PaperTradingEngine
from risk_management.risk_manager import analyze as risk_analyze
from strategy.engine import analyze as strategy_analyze


def _frame(side):
    if side == "BUY":
        rows = [
            {"Close": 100, "EMA20": 99, "EMA50": 98, "RSI": 60, "MACD": 2, "MACD_SIGNAL": 1, "MACD_HIST": 1, "BBM": 99, "ADX": 30},
            {"Close": 102, "EMA20": 100, "EMA50": 98.5, "RSI": 62, "MACD": 2.5, "MACD_SIGNAL": 1.2, "MACD_HIST": 1.3, "BBM": 100, "ADX": 30},
        ]
    elif side == "SELL":
        rows = [
            {"Close": 100, "EMA20": 101, "EMA50": 102, "RSI": 40, "MACD": -2, "MACD_SIGNAL": -1, "MACD_HIST": -1, "BBM": 101, "ADX": 30},
            {"Close": 98, "EMA20": 100, "EMA50": 101.5, "RSI": 38, "MACD": -2.5, "MACD_SIGNAL": -1.2, "MACD_HIST": -1.3, "BBM": 100, "ADX": 30},
        ]
    else:
        rows = [
            {"Close": 100, "EMA20": 100, "EMA50": 100, "RSI": 50, "MACD": 0, "MACD_SIGNAL": 0, "MACD_HIST": 0, "BBM": 100, "ADX": 15},
            {"Close": 100, "EMA20": 100, "EMA50": 100, "RSI": 50, "MACD": 0, "MACD_SIGNAL": 0, "MACD_HIST": 0, "BBM": 100, "ADX": 15},
        ]
    return pd.DataFrame(rows)


def test_sell_direction_is_not_overridden_by_daily_weekly_buy():
    data = {tf: _frame("SELL") for tf in ["1m", "5m", "15m", "30m", "1h", "2h", "4h"]}
    data.update({"1d": _frame("BUY"), "1w": _frame("BUY"), "1M": _frame("HOLD")})
    result = strategy_analyze(data)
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
