"""
Comprehensive verification of S6.4.3 Cost-Adjusted Break-Even & Exit Precision (FIX-03).

Mathematical Reference & Specification:
Under S6.4.3, Break-Even stop protection moves the stop loss to an exact cost-adjusted level
such that exiting at the break-even stop covers:
1. The remaining position's allocated entry commission.
2. The remaining position's modeled adverse exit costs (half-spread + slippage).
3. The remaining position's exit commission.

Mathematical Formulations:
- BUY:
    new_stop = max(entry_ref, (entry_fill + allocated_fee) / ((1 - fee) * (1 - adverse))) + offset
- SELL:
    new_stop = min(entry_ref, (entry_fill - allocated_fee) / ((1 + fee) * (1 + adverse))) - offset

Scope of Protection:
Break-even protects the remaining open position leg while respecting already-settled
partial take-profit profits. It avoids double-debiting commissions or retroactively
altering realized partial P&L.
"""
from pathlib import Path
import pytest

from paper_trading.engine import PaperTradingEngine


def _make_engine(tmp_path: Path, **kwargs) -> PaperTradingEngine:
    state_file = tmp_path / "paper_state.json"
    journal_db = tmp_path / "trading_journal.db"
    trades_csv = tmp_path / "trades.csv"
    defaults = {
        "initial_balance": 10000.0,
        "state_file": state_file,
        "journal_db": journal_db,
        "trades_csv": trades_csv,
        "allow_synthetic_sell": True,
    }
    defaults.update(kwargs)
    return PaperTradingEngine(**defaults)


def test_scenario_1_zero_fees_zero_friction_preserves_nominal_entry(tmp_path: Path):
    """Zero friction: break-even stop is placed exactly at entry reference price."""
    engine = _make_engine(
        tmp_path,
        trading_costs_enabled=False,
        fee_rate=0.0,
        spread_enabled=False,
        slippage_enabled=False,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    engine.update_price(110.0)  # triggers BE
    
    pos = engine.get_open_position()
    assert pos["break_even_activated"] is True
    assert pos["stop_loss"] == 100.0  # Exactly nominal entry reference


def test_scenario_2_fees_only_buy_and_sell(tmp_path: Path):
    """Fees only: verifies exact mathematical cost-adjusted break-even for BUY and SELL."""
    fee_rate = 0.001  # 0.1%
    
    # BUY
    engine_buy = _make_engine(tmp_path / "buy", trading_costs_enabled=True, fee_rate=fee_rate, spread_enabled=False, slippage_enabled=False)
    engine_buy.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    engine_buy.update_price(110.0)
    pos_buy = engine_buy.get_open_position()
    assert pos_buy["break_even_activated"] is True
    # (100.0 + 0.10) / (1 - 0.001) = 100.10 / 0.999 = 100.2002002
    expected_buy = 100.10 / 0.999
    assert pos_buy["stop_loss"] == pytest.approx(expected_buy, rel=1e-6)

    # SELL
    engine_sell = _make_engine(tmp_path / "sell", trading_costs_enabled=True, fee_rate=fee_rate, spread_enabled=False, slippage_enabled=False)
    engine_sell.open_trade("SELL", 100.0, 110.0, 80.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    engine_sell.update_price(90.0)
    pos_sell = engine_sell.get_open_position()
    assert pos_sell["break_even_activated"] is True
    # (100.0 - 0.10) / (1 + 0.001) = 99.90 / 1.001 = 99.8001998
    expected_sell = 99.90 / 1.001
    assert pos_sell["stop_loss"] == pytest.approx(expected_sell, rel=1e-6)


def test_scenario_3_spread_only_buy_and_sell(tmp_path: Path):
    """Spread only: verifies adverse entry half-spread and exit half-spread recovery."""
    spread_bps = 10.0  # half spread = 0.0005
    
    # BUY
    engine_buy = _make_engine(tmp_path / "buy_sp", trading_costs_enabled=False, fee_rate=0.0, spread_enabled=True, spread_bps=spread_bps, slippage_enabled=False)
    engine_buy.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    engine_buy.update_price(110.0)
    pos_buy = engine_buy.get_open_position()
    assert pos_buy["break_even_activated"] is True
    # entry_fill = 100.05. exit_adverse = 0.0005. new_stop = 100.05 / 0.9995 = 100.10005
    assert pos_buy["stop_loss"] == pytest.approx(100.05 / 0.9995, rel=1e-6)

    # SELL
    engine_sell = _make_engine(tmp_path / "sell_sp", trading_costs_enabled=False, fee_rate=0.0, spread_enabled=True, spread_bps=spread_bps, slippage_enabled=False)
    engine_sell.open_trade("SELL", 100.0, 110.0, 80.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    engine_sell.update_price(90.0)
    pos_sell = engine_sell.get_open_position()
    assert pos_sell["break_even_activated"] is True
    # entry_fill = 99.95. exit_adverse = 0.0005. new_stop = 99.95 / 1.0005 = 99.9000499
    assert pos_sell["stop_loss"] == pytest.approx(99.95 / 1.0005, rel=1e-6)


def test_scenario_4_combined_execution_costs_net_pnl_at_be_exit(tmp_path: Path):
    """Combined costs (fees + spread + slippage): exiting at BE yields net P&L >= 0."""
    fee_rate = 0.001
    spread_bps = 10.0   # half spread = 0.0005
    slippage_bps = 5.0  # slippage = 0.0005 -> total adverse = 0.001

    engine = _make_engine(
        tmp_path,
        trading_costs_enabled=True,
        fee_rate=fee_rate,
        spread_enabled=True,
        spread_bps=spread_bps,
        slippage_enabled=True,
        slippage_bps=slippage_bps,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    
    # 1. Trigger BE
    engine.update_price(110.0)
    pos = engine.get_open_position()
    be_stop = pos["stop_loss"]
    
    # 2. Market retreats and hits exact BE stop reference price
    engine.update_price(be_stop)
    assert engine.has_open_position() is False
    
    history = engine.get_trade_history()
    assert len(history) == 1
    trade = history[0]
    # Under cost-adjusted BE, net realized P&L is non-negative (>= -1e-6 accounting for floating point precision)
    assert trade["net_realized_pnl"] >= -1e-6


def test_scenario_5_partial_close_followed_by_cost_adjusted_breakeven(tmp_path: Path):
    """Partial TP followed by BE: remaining leg costs are recovered without double debiting."""
    fee_rate = 0.001
    engine = _make_engine(
        tmp_path,
        trading_costs_enabled=True,
        fee_rate=fee_rate,
        spread_enabled=False,
        slippage_enabled=False,
    )
    # Open 10 units at 100. Total entry fee = 1.0 USDT.
    engine.open_trade(
        "BUY", 100.0, 90.0, 120.0, 10.0,
        partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5,
        break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0,
    )
    
    # Price hits 110.0: triggers partial close of 5 units and moves stop to cost-adjusted BE
    engine.update_price(110.0)
    pos = engine.get_open_position()
    assert pos["remaining_position_size"] == 5.0
    assert pos["partial_taken"] is True
    assert pos["break_even_activated"] is True
    
    # Unallocated entry fee for remaining 5 units is 0.50 USDT (0.10 USDT per unit)
    # Remaining leg stop: (100.0 + 0.10) / (1 - 0.001) = 100.2002002
    assert pos["stop_loss"] == pytest.approx(100.10 / 0.999, rel=1e-6)
    
    # Market hits BE stop
    engine.update_price(pos["stop_loss"])
    assert engine.has_open_position() is False
    
    trade = engine.get_trade_history()[0]
    # Trade finished in overall net profit due to partial TP + BE remaining leg
    assert trade["net_realized_pnl"] > 0.0
    assert trade["total_fees"] == pytest.approx(1.0 + 0.55 + (pos["stop_loss"] * 5.0 * 0.001), rel=1e-4)


def test_scenario_6_restart_persistence_preserves_cost_adjusted_stop(tmp_path: Path):
    """Engine restart retains exact cost-adjusted break-even stop level and activation state."""
    state_file = tmp_path / "paper_state.json"
    engine1 = _make_engine(tmp_path, trading_costs_enabled=True, fee_rate=0.001)
    engine1.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    engine1.update_price(110.0)
    
    saved_stop = engine1.get_open_position()["stop_loss"]
    assert engine1.get_open_position()["break_even_activated"] is True
    
    # Re-instantiate engine pointing at same state file
    engine2 = PaperTradingEngine(
        initial_balance=10000.0,
        state_file=state_file,
        trading_costs_enabled=True,
        fee_rate=0.001,
    )
    pos2 = engine2.get_open_position()
    assert pos2["break_even_activated"] is True
    assert pos2["stop_loss"] == saved_stop
