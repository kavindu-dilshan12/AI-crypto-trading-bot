import math
from pathlib import Path
import pytest

from execution.safety import (
    can_execute,
    check_execution,
    validate_balance,
    validate_confidence,
    validate_position_size,
    validate_prices,
    validate_risk_reward,
    validate_signal,
)
from paper_trading.engine import PaperTradingEngine


# ============================================================================
# 1. open_trade() Rejection of NaN and Infinity
# ============================================================================

@pytest.mark.parametrize("param_name, bad_value", [
    ("entry_price", float("nan")),
    ("entry_price", float("inf")),
    ("entry_price", float("-inf")),
    ("stop_loss", float("nan")),
    ("stop_loss", float("inf")),
    ("stop_loss", float("-inf")),
    ("take_profit", float("nan")),
    ("take_profit", float("inf")),
    ("take_profit", float("-inf")),
    ("position_size", float("nan")),
    ("position_size", float("inf")),
    ("position_size", float("-inf")),
    ("confidence", float("nan")),
    ("confidence", float("inf")),
    ("confidence", float("-inf")),
    ("risk_reward", float("nan")),
    ("risk_reward", float("inf")),
    ("risk_reward", float("-inf")),
])
def test_open_trade_rejects_nan_and_infinity(tmp_path, param_name, bad_value):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    kwargs = {
        "signal": "BUY",
        "entry_price": 60000.0,
        "stop_loss": 59000.0,
        "take_profit": 62000.0,
        "position_size": 0.1,
        "confidence": 85.0,
        "risk_reward": 2.0,
    }
    kwargs[param_name] = bad_value

    res = engine.open_trade(**kwargs)
    assert res["success"] is False
    assert engine.open_position is None
    assert engine.trade_counter == 0


# ============================================================================
# 2. open_trade() Rejection of Zero and Negative Prices/Sizes
# ============================================================================

@pytest.mark.parametrize("param_name, bad_value", [
    ("entry_price", 0.0),
    ("entry_price", -100.0),
    ("stop_loss", 0.0),
    ("stop_loss", -50.0),
    ("take_profit", 0.0),
    ("take_profit", -50.0),
    ("position_size", 0.0),
    ("position_size", -0.5),
])
def test_open_trade_rejects_zero_and_negative_prices_or_sizes(tmp_path, param_name, bad_value):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    kwargs = {
        "signal": "BUY",
        "entry_price": 60000.0,
        "stop_loss": 59000.0,
        "take_profit": 62000.0,
        "position_size": 0.1,
        "confidence": 85.0,
        "risk_reward": 2.0,
    }
    kwargs[param_name] = bad_value

    res = engine.open_trade(**kwargs)
    assert res["success"] is False
    assert engine.open_position is None
    assert engine.trade_counter == 0


# ============================================================================
# 3. open_trade() Rejection on Zero or Negative Balance
# ============================================================================

@pytest.mark.parametrize("balance", [0.0, -100.0, -0.0001, float("nan"), float("-inf")])
def test_open_trade_rejects_zero_or_negative_balance(tmp_path, balance):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.balance = balance

    res = engine.open_trade(
        signal="BUY",
        entry_price=60000.0,
        stop_loss=59000.0,
        take_profit=62000.0,
        position_size=0.1,
    )
    assert res["success"] is False
    assert "balance" in res["reason"].lower()
    assert engine.open_position is None
    assert engine.trade_counter == 0


# ============================================================================
# 4. open_trade() Rejection on Balance-Adjusted Zero/Negative Quantity
# ============================================================================

def test_open_trade_rejects_balance_adjusted_non_positive_quantity(tmp_path):
    state_file = tmp_path / "paper_state.json"
    # Even if balance is tiny positive, if size calculation leads to zero or invalid
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.balance = 0.0  # Zero balance must be rejected
    res = engine.open_trade(
        signal="BUY",
        entry_price=60000.0,
        stop_loss=59000.0,
        take_profit=62000.0,
        position_size=1.0,
    )
    assert res["success"] is False
    assert engine.open_position is None


# ============================================================================
# 5. Failed open_trade() Does Not Mutate State
# ============================================================================

def test_failed_open_trade_preserves_state_cleanly(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    initial_counter = engine.trade_counter
    initial_balance = engine.balance
    initial_history_len = len(engine.trade_history)

    # Attempt multiple invalid opens
    engine.open_trade("BUY", float("nan"), 59000.0, 62000.0, 0.1)
    engine.open_trade("BUY", 60000.0, float("inf"), 62000.0, 0.1)
    engine.open_trade("BUY", 60000.0, 59000.0, -100.0, 0.1)
    engine.open_trade("BUY", 60000.0, 59000.0, 62000.0, 0.0)
    engine.open_trade("BUY", 60000.0, 63000.0, 62000.0, 0.1)  # Invalid BUY levels

    assert engine.trade_counter == initial_counter
    assert engine.balance == initial_balance
    assert len(engine.trade_history) == initial_history_len
    assert engine.open_position is None


# ============================================================================
# 6. update_price() Rejection of Non-Finite and Non-Positive Values
# ============================================================================

@pytest.mark.parametrize("bad_price", [
    float("nan"),
    float("inf"),
    float("-inf"),
    0.0,
    -500.0,
    "not_a_number",
])
def test_update_price_rejects_invalid_values(tmp_path, bad_price):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    open_res = engine.open_trade(
        signal="BUY",
        entry_price=60000.0,
        stop_loss=58000.0,
        take_profit=64000.0,
        position_size=0.1,
    )
    assert open_res["success"] is True

    initial_highest = engine.open_position["highest_price"]
    initial_lowest = engine.open_position["lowest_price"]
    initial_current = engine.open_position["current_price"]
    initial_pnl = engine.open_position["unrealized_pnl"]

    res = engine.update_price(bad_price)
    assert res["status"] == "ERROR"
    assert "reason" in res

    # Open position state must be unmutated
    assert engine.open_position["highest_price"] == initial_highest
    assert engine.open_position["lowest_price"] == initial_lowest
    assert engine.open_position["current_price"] == initial_current
    assert engine.open_position["unrealized_pnl"] == initial_pnl
    assert math.isfinite(engine.max_equity_drawdown)


# ============================================================================
# 7. close_trade() Rejection of Non-Finite and Non-Positive Values
# ============================================================================

@pytest.mark.parametrize("bad_price", [
    float("nan"),
    float("inf"),
    float("-inf"),
    0.0,
    -1000.0,
    "invalid",
])
def test_close_trade_rejects_invalid_values(tmp_path, bad_price):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    engine.open_trade(
        signal="BUY",
        entry_price=60000.0,
        stop_loss=58000.0,
        take_profit=64000.0,
        position_size=0.1,
    )
    assert engine.has_open_position() is True
    initial_balance = engine.balance

    res = engine.close_trade(bad_price)
    assert res["status"] == "ERROR"
    assert engine.has_open_position() is True
    assert engine.balance == initial_balance
    assert len(engine.trade_history) == 0


# ============================================================================
# 8. process_candle() Rejection of Invalid OHLC and Inverted Geometry
# ============================================================================

@pytest.mark.parametrize("bad_candle", [
    {"Open": float("nan"), "High": 61000.0, "Low": 59000.0, "Close": 60500.0},
    {"Open": 60000.0, "High": float("inf"), "Low": 59000.0, "Close": 60500.0},
    {"Open": 60000.0, "High": 61000.0, "Low": -59000.0, "Close": 60500.0},
    {"Open": 60000.0, "High": 61000.0, "Low": 59000.0, "Close": 0.0},
    # Inverted geometry: High < Low
    {"Open": 60000.0, "High": 58000.0, "Low": 61000.0, "Close": 59000.0},
    # High < Open
    {"Open": 62000.0, "High": 61000.0, "Low": 59000.0, "Close": 60000.0},
    # Low > Close
    {"Open": 60000.0, "High": 61000.0, "Low": 59500.0, "Close": 59000.0},
    # Missing key
    {"Open": 60000.0, "High": 61000.0, "Low": 59000.0},
])
def test_process_candle_rejects_invalid_candles(tmp_path, bad_candle):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    engine.open_trade(
        signal="BUY",
        entry_price=60000.0,
        stop_loss=58000.0,
        take_profit=64000.0,
        position_size=0.1,
    )
    initial_highest = engine.open_position["highest_price"]
    initial_lowest = engine.open_position["lowest_price"]

    res = engine.process_candle(bad_candle)
    assert res["status"] == "ERROR"
    assert engine.has_open_position() is True
    assert engine.open_position["highest_price"] == initial_highest
    assert engine.open_position["lowest_price"] == initial_lowest


# ============================================================================
# 9. State Persistence Rejection of Non-Finite Values (allow_nan=False)
# ============================================================================

def test_state_persistence_rejects_nan_and_preserves_file(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    # Initial file is valid
    assert state_file.exists()
    original_text = state_file.read_text(encoding="utf-8")

    # Artificially inject NaN into in-memory balance
    engine.balance = float("nan")

    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine._save_state()

    # The persisted file must remain completely uncorrupted
    assert state_file.read_text(encoding="utf-8") == original_text
    assert not state_file.with_suffix(".json.tmp").exists()

    # Reload from file must load the untouched valid balance
    reloaded = PaperTradingEngine(state_file=state_file)
    assert reloaded.balance == 10000.0
    assert math.isfinite(reloaded.balance)


# ============================================================================
# 10. get_statistics(), get_equity(), get_unrealized_pnl() Edge Cases
# ============================================================================

def test_statistics_and_pnl_safe_on_edge_cases(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    # No open position
    assert engine.get_unrealized_pnl() == 0.0
    assert engine.get_unrealized_pnl(float("nan")) == 0.0
    assert engine.get_unrealized_pnl(float("inf")) == 0.0
    assert engine.get_equity(float("nan")) == 10000.0

    stats = engine.get_statistics()
    assert stats["total_trades"] == 0
    assert stats["profit_factor"] == 0.0
    assert stats["win_rate"] == 0.0
    assert math.isfinite(stats["current_balance"])
    assert math.isfinite(stats["equity"])
    assert math.isfinite(stats["max_drawdown"])

    # Open position edge case with NaN current price
    engine.open_trade("BUY", 60000.0, 58000.0, 64000.0, 0.1)
    pnl = engine.get_unrealized_pnl(float("nan"))
    assert pnl == 0.0
    eq = engine.get_equity(float("nan"))
    assert math.isfinite(eq)


# ============================================================================
# 11. Normal BUY and SELL Trades Continue to Function Identically
# ============================================================================

def test_normal_buy_and_sell_trade_lifecycle(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    # 1. Normal BUY Trade: Entry 60000, Size 0.1, Exit 62000 (+200 profit)
    buy_res = engine.open_trade("BUY", 60000.0, 58000.0, 64000.0, 0.1)
    assert buy_res["success"] is True

    update_res = engine.update_price(61000.0)
    assert update_res["status"] == "OPEN"
    assert update_res["pnl"] == 100.0

    close_res = engine.close_trade(62000.0, reason="MANUAL")
    assert close_res["status"] == "CLOSED"
    assert close_res["pnl"] == 200.0
    assert engine.balance == 10200.0
    assert not engine.has_open_position()

    # 2. Normal SELL Trade: Entry 60000, Size 0.1, Exit 58000 (+200 profit)
    sell_res = engine.open_trade("SELL", 60000.0, 62000.0, 56000.0, 0.1)
    assert sell_res["success"] is True

    update_res2 = engine.update_price(59000.0)
    assert update_res2["status"] == "OPEN"
    assert update_res2["pnl"] == 100.0

    close_res2 = engine.close_trade(58000.0, reason="MANUAL")
    assert close_res2["status"] == "CLOSED"
    assert close_res2["pnl"] == 200.0
    assert engine.balance == 10400.0
    assert not engine.has_open_position()

    stats = engine.get_statistics()
    assert stats["total_trades"] == 2
    assert stats["wins"] == 2
    assert stats["losses"] == 0
    assert stats["win_rate"] == 100.0
    assert stats["realized_pnl"] == 400.0


# ============================================================================
# 12. Execution Safety Engine Rejection of NaN and Infinity
# ============================================================================

def test_execution_safety_rejects_nan_and_infinity():
    # Confidence
    for bad in [float("nan"), float("inf"), float("-inf")]:
        ok, msg = validate_confidence(bad)
        assert ok is False
        assert "finite" in msg.lower() or "invalid" in msg.lower()

    # Risk / Reward
    for bad in [float("nan"), float("inf"), float("-inf")]:
        ok, msg = validate_risk_reward(bad)
        assert ok is False
        assert "finite" in msg.lower() or "invalid" in msg.lower()

    # Prices (BUY & SELL)
    for bad in [float("nan"), float("inf"), float("-inf")]:
        ok, msg = validate_prices("BUY", bad, 59000.0, 62000.0)
        assert ok is False
        ok, msg = validate_prices("BUY", 60000.0, bad, 62000.0)
        assert ok is False
        ok, msg = validate_prices("BUY", 60000.0, 59000.0, bad)
        assert ok is False
        ok, msg = validate_prices("SELL", bad, 61000.0, 58000.0)
        assert ok is False

    # Position size
    for bad in [float("nan"), float("inf"), float("-inf")]:
        ok, msg = validate_position_size(bad)
        assert ok is False

    # Balance
    for bad in [float("nan"), float("inf"), float("-inf")]:
        ok, msg = validate_balance(bad)
        assert ok is False

    # can_execute
    for bad in [float("nan"), float("inf"), float("-inf")]:
        ok, msg = can_execute("BUY", confidence=bad)
        assert ok is False

    # check_execution full plan
    res = check_execution(
        signal="BUY",
        confidence=float("nan"),
        entry=60000.0,
        stop_loss=59000.0,
        take_profit=62000.0,
        position_size=0.1,
        risk_reward=2.0,
        balance=10000.0,
    )
    assert res["allowed"] is False

