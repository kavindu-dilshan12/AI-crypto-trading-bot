import math
from pathlib import Path
import pytest

from paper_trading.engine import PaperTradingEngine


# ============================================================================
# 1. Exact Stop Hits (update_price and process_candle)
# ============================================================================

def test_buy_stop_hit_at_exact_stop_price():
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    res = engine.update_price(95.0)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "STOP_LOSS"
    assert res["trade"]["exit_price"] == 95.0
    assert res["trade"]["realized_pnl"] == -5.0
    assert engine.get_balance() == 9995.0


def test_sell_stop_hit_at_exact_stop_price():
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("SELL", 100.0, 105.0, 90.0, 1.0)
    res = engine.update_price(105.0)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "STOP_LOSS"
    assert res["trade"]["exit_price"] == 105.0
    assert res["trade"]["realized_pnl"] == -5.0
    assert engine.get_balance() == 9995.0


# ============================================================================
# 2. Ticker Adverse Gaps (update_price)
# ============================================================================

def test_buy_ticker_gap_below_stop():
    """In live tick polling, price drops directly to 92.0 (below SL 95.0)."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 2.0)
    res = engine.update_price(92.0)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "STOP_LOSS"
    # Fill must be at the observed adverse market price (92.0), not the theoretical 95.0
    assert res["trade"]["exit_price"] == 92.0
    # Realized loss: (92.0 - 100.0) * 2.0 = -16.0
    assert res["trade"]["realized_pnl"] == -16.0
    assert engine.get_balance() == 9984.0


def test_sell_ticker_gap_above_stop():
    """In live tick polling, price jumps directly to 108.0 (above SL 105.0)."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("SELL", 100.0, 105.0, 90.0, 2.0)
    res = engine.update_price(108.0)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "STOP_LOSS"
    # Fill must be at the observed adverse market price (108.0), not the theoretical 105.0
    assert res["trade"]["exit_price"] == 108.0
    # Realized loss: (100.0 - 108.0) * 2.0 = -16.0
    assert res["trade"]["realized_pnl"] == -16.0
    assert engine.get_balance() == 9984.0


# ============================================================================
# 3. Candle Opening Adverse Gaps (process_candle)
# ============================================================================

def test_buy_candle_opens_below_stop():
    """Candle opens at 90.0 (below SL 95.0). Exit must fill at candle Open (90.0)."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    candle = {"Open": 90.0, "High": 91.0, "Low": 88.0, "Close": 89.0}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_LOSS"
    assert res["trade"]["exit_price"] == 90.0
    assert res["trade"]["realized_pnl"] == -10.0
    assert engine.get_balance() == 9990.0


def test_sell_candle_opens_above_stop():
    """Candle opens at 110.0 (above SL 105.0). Exit must fill at candle Open (110.0)."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("SELL", 100.0, 105.0, 90.0, 1.0)
    candle = {"Open": 110.0, "High": 112.0, "Low": 109.0, "Close": 111.0}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_LOSS"
    assert res["trade"]["exit_price"] == 110.0
    assert res["trade"]["realized_pnl"] == -10.0
    assert engine.get_balance() == 9990.0


# ============================================================================
# 4. Candle Touches Stop Without Opening Gap (process_candle)
# ============================================================================

def test_buy_candle_touches_stop_without_opening_gap():
    """Candle opens at 98.0 (above SL 95.0) and trades down to Low 94.0. Fills at 95.0."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    candle = {"Open": 98.0, "High": 99.0, "Low": 94.0, "Close": 94.5}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_LOSS"
    assert res["trade"]["exit_price"] == 95.0
    assert res["trade"]["realized_pnl"] == -5.0
    assert engine.get_balance() == 9995.0


def test_sell_candle_touches_stop_without_opening_gap():
    """Candle opens at 102.0 (below SL 105.0) and trades up to High 106.0. Fills at 105.0."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("SELL", 100.0, 105.0, 90.0, 1.0)
    candle = {"Open": 102.0, "High": 106.0, "Low": 101.0, "Close": 105.5}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_LOSS"
    assert res["trade"]["exit_price"] == 105.0
    assert res["trade"]["realized_pnl"] == -5.0
    assert engine.get_balance() == 9995.0


# ============================================================================
# 5. Ambiguous Candle (Both SL and TP Touched)
# ============================================================================

def test_both_sl_and_tp_touched_preserves_conservative_stop_first():
    """When both SL and TP are touched, conservative stop-first policy is preserved."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    # Candle opens at 100, touches TP at 112, touches SL at 93
    candle = {"Open": 100.0, "High": 112.0, "Low": 93.0, "Close": 105.0}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_AMBIGUOUS"
    assert res["trade"]["exit_price"] == 95.0
    assert res["trade"]["realized_pnl"] == -5.0


def test_both_sl_and_tp_touched_with_adverse_opening_gap():
    """When candle opens below SL and also touches TP, stop-first policy fills at Open."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    # Gapped open below SL
    candle = {"Open": 92.0, "High": 112.0, "Low": 91.0, "Close": 108.0}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_AMBIGUOUS"
    assert res["trade"]["exit_price"] == 92.0
    assert res["trade"]["realized_pnl"] == -8.0


# ============================================================================
# 6. Existing Pre-Active Dynamic Stops (Trailing & Break-Even)
# ============================================================================

def test_existing_trailing_stop_crossed_by_opening_gap():
    """
    Trailing stop was moved to 106.25 in previous candle.
    Next candle opens at 98.0 (below trailing stop 106.25).
    Must fill at Open 98.0.
    """
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 130.0, 1.0, partial_tp_enabled=False)
    # Candle 1: price advances to 110.0 (2R). Trailing stop moves to 110 - 3.75 = 106.25.
    engine.process_candle({"Open": 107.0, "High": 110.0, "Low": 107.0, "Close": 109.5})
    assert engine.has_open_position()
    assert engine.get_open_position()["stop_loss"] == 106.25

    # Candle 2: opens at 98.0 (adverse gap below trailing stop)
    res = engine.process_candle({"Open": 98.0, "High": 99.0, "Low": 97.0, "Close": 98.0})
    assert res["status"] == "CLOSED"
    assert res["trade"]["exit_price"] == 98.0
    # Entry 100.0, exit 98.0 -> PnL = -2.0
    assert res["trade"]["realized_pnl"] == -2.0
    assert engine.get_balance() == 9998.0


def test_existing_breakeven_stop_crossed_by_opening_gap():
    """
    Break-even stop was moved to 100.0 in previous tick.
    Next candle opens at 96.0 (below break-even 100.0).
    Must fill at Open 96.0.
    """
    engine = PaperTradingEngine(10000.0)
    # Disable partial TP to isolate BE gap
    engine.open_trade("BUY", 100.0, 95.0, 130.0, 1.0, partial_tp_enabled=False)
    # Candle 1: reaches 106.0 (+1.2R). BE triggers to 100.0.
    engine.process_candle({"Open": 102.0, "High": 106.0, "Low": 102.0, "Close": 105.5})
    assert engine.has_open_position()
    assert engine.get_open_position()["stop_loss"] == 100.0

    # Candle 2: opens at 96.0 (adverse gap below break-even)
    res = engine.process_candle({"Open": 96.0, "High": 97.0, "Low": 95.0, "Close": 95.5})
    assert res["status"] == "CLOSED"
    assert res["trade"]["exit_price"] == 96.0
    # Entry 100.0, exit 96.0 -> PnL = -4.0
    assert res["trade"]["realized_pnl"] == -4.0
    assert engine.get_balance() == 9996.0


# ============================================================================
# 7. Take-Profit Fills Preserved Unchanged
# ============================================================================

def test_take_profit_behavior_unchanged_update_price():
    """Take-profit in update_price continues to fill at target price."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, partial_tp_enabled=False)
    res = engine.update_price(112.0)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "TAKE_PROFIT"
    assert res["trade"]["exit_price"] == 110.0
    assert res["trade"]["realized_pnl"] == 10.0
    assert engine.get_balance() == 10010.0


def test_take_profit_behavior_unchanged_process_candle():
    """Take-profit in process_candle continues to fill at target price."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, partial_tp_enabled=False, trailing_stop_enabled=False)
    res = engine.process_candle({"Open": 108.0, "High": 115.0, "Low": 107.0, "Close": 114.0})
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_TAKE_PROFIT"
    assert res["trade"]["exit_price"] == 110.0
    assert res["trade"]["realized_pnl"] == 10.0
    assert engine.get_balance() == 10010.0


# ============================================================================
# 8. Balance & Equity Consistency
# ============================================================================

def test_balance_and_equity_consistency_after_gapped_exit():
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 2.0)
    engine.update_price(91.0)  # Gapped exit at 91.0
    snap = engine.get_account_snapshot()
    expected_pnl = (91.0 - 100.0) * 2.0  # -18.0
    assert snap["realized_pnl"] == expected_pnl
    assert snap["unrealized_pnl"] == 0.0
    assert snap["balance"] == 10000.0 + expected_pnl
    assert snap["equity"] == snap["balance"]
    assert not engine.has_open_position()


# ============================================================================
# 9. Numeric Safety & Rejection Preserved
# ============================================================================

def test_numeric_safety_rejection_preserved():
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    assert engine.update_price(float("nan"))["status"] == "ERROR"
    assert engine.update_price(float("inf"))["status"] == "ERROR"
    assert engine.update_price(-10.0)["status"] == "ERROR"
    assert engine.process_candle({"Open": float("nan"), "High": 105.0, "Low": 98.0, "Close": 100.0})["status"] == "ERROR"
    assert engine.has_open_position()


# ============================================================================
# 10. Schema and History Compatibility
# ============================================================================

def test_state_schema_version_and_history_contract(tmp_path: Path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.update_price(93.0)  # Gap stop exit

    # Verify reload from disk
    reloaded = PaperTradingEngine(10000.0, state_file=state_file)
    assert reloaded.SCHEMA_VERSION == 5
    assert len(reloaded.get_trade_history()) == 1
    trade = reloaded.get_trade_history()[0]
    assert trade["exit_price"] == 93.0
    assert trade["realized_pnl"] == -7.0
    assert trade["close_reason"] == "STOP_LOSS"
    assert trade["status"] == "CLOSED"
    assert reloaded.get_balance() == 9993.0
