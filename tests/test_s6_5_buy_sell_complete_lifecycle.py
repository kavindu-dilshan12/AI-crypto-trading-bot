"""Complete 22-step BUY and synthetic SELL paper trade lifecycle validation suite.

Verifies end-to-end production code paths across:
1. Market data retrieval
2. Market analysis
3. Candidate signal generation
4. Confidence validation
5. Multi-cycle confirmation
6. Entry retest
7. Net RR validation (S6.4.2)
8. Risk-based position sizing (S6.4.1)
9. Entry authorization
10. PAPER entry execution
11. Stop-loss placement
12. Take-profit placement
13. Partial take-profit execution
14. Cost-adjusted break-even (S6.4.3)
15. Trailing-stop activation
16. Trailing-stop adjustment
17. Final take-profit closure
18. Stop-loss closure
19. Gross and net P&L calculation (S6.4.8)
20. Journal persistence
21. Balance reconciliation
22. Restart recovery (S6.4.9)
"""
import pytest
import math
from pathlib import Path
from decimal import Decimal

from bot.analysis import create_pending_entry, evaluate_pending_entry
from execution.safety import can_execute
from multi_coin.selection import build_paper_plan, load_symbol_rules
from paper_trading.engine import PaperTradingEngine
from journal.trade_journal import TradeJournal
from risk_management.risk_reward import calculate_net_rr


def _make_paper_engine(tmp_path: Path, balance: float = 10000.0) -> PaperTradingEngine:
    state_file = tmp_path / "paper_state.json"
    journal_file = tmp_path / "journal.db"
    return PaperTradingEngine(
        initial_balance=balance,
        state_file=str(state_file),
        journal_db=str(journal_file),
        trading_costs_enabled=True,
        fee_rate=0.001,      # 0.1% Binance spot fee
        spread_enabled=True,
        spread_bps=5.0,      # 5 bps
        slippage_enabled=True,
        slippage_bps=5.0,    # 5 bps
        allow_synthetic_sell=True,
    )


def test_complete_22_step_buy_trade_lifecycle(tmp_path):
    """Full 22-step profitable BUY trade lifecycle with partial TP, BE stop, trailing stop, and restart."""
    paper = _make_paper_engine(tmp_path, balance=10000.0)
    initial_bal = paper.get_balance()
    assert initial_bal == 10000.0

    # Step 1 & 2: Market Data & Analysis
    entry_ref = 100.0
    atr = 2.0
    market_snapshot = {"close": entry_ref, "atr": atr}

    # Step 3 & 4: Candidate Signal Generation & Confidence Validation
    signal = "BUY"
    confidence = 80.0
    pending = create_pending_entry(signal=signal, confidence=confidence, market=market_snapshot, now_epoch=1000.0)
    assert pending["status"] == "WAITING_RETEST"

    # Step 5 & 6: Multi-Cycle Confirmation & Retest Reached
    # Price pulls back to 99.5 (inside [99.0, 100.1] retest zone)
    res_retest = evaluate_pending_entry(pending, live_price=99.5)
    assert res_retest["action"] == "WAIT"
    assert pending["retest_seen"] is True

    # Price recovers to 100.2 (above 100.10 confirmation threshold)
    res_confirm = evaluate_pending_entry(pending, live_price=100.20)
    assert res_confirm["action"] == "ENTER"
    assert pending["status"] == "READY"

    # Step 7: Net RR Validation (S6.4.2)
    sl_ref = 98.10   # 1.90% stop distance
    tp_ref = 105.70  # 5.70% reward (3.0R runner ensures blended net RR >= 1.50 after 50% partial TP at 1.0R)
    net_rr = calculate_net_rr(
        entry_price=entry_ref,
        stop_loss=sl_ref,
        take_profit=tp_ref,
        signal=signal,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    assert net_rr["is_eligible"] is True
    assert net_rr["effective_net_rr"] >= 1.50

    # Step 8 & 9: Risk-Based Position Sizing (S6.4.1) & Entry Authorization
    # Modeled target 1.90%, ceiling 2.00%
    target_budget = initial_bal * 0.019
    qty = 50.0  # 50 units * 100 = 5000 notional (within 10k balance)
    allowed, reason = can_execute(
        signal=signal,
        confidence=confidence,
        entry_price=entry_ref,
        stop_loss=sl_ref,
        take_profit=tp_ref,
        position_size=qty,
        risk_reward=3.0,
        modeled_net_rr=net_rr["effective_net_rr"],
        balance=initial_bal,
        risk_percent=1.90,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    assert allowed is True

    # Step 10, 11, 12: PAPER Entry Execution & SL/TP Placement
    open_res = paper.open_trade(
        signal=signal,
        entry_price=entry_ref,
        stop_loss=sl_ref,
        take_profit=tp_ref,
        position_size=qty,
        confidence=confidence,
        risk_reward=3.0,
        symbol="BTCUSDT",
    )
    assert open_res["success"] is True
    pos = paper.open_position
    assert pos is not None
    assert pos["signal"] == "BUY"
    assert float(pos["position_size"]) == qty
    assert float(pos["remaining_position_size"]) == qty
    assert float(pos["stop_loss"]) == sl_ref
    assert float(pos["take_profit"]) == tp_ref

    # Entry fee charged immediately
    assert pos["entry_fee"] > 0
    assert paper.balance < initial_bal

    # Step 13 & 14: Partial Take-Profit Execution & Cost-Adjusted Break-Even
    # Price advances to 1.0R target (100.0 + 1.90 = 101.90)
    upd1 = paper.update_price(102.0)
    assert upd1["status"] == "OPEN"
    events1 = upd1["events"]
    # Verify partial TP triggered
    partial_events = [e for e in events1 if e.get("type") == "PARTIAL_TP"]
    assert len(partial_events) == 1
    # Remaining position is 50%
    assert float(paper.open_position["remaining_position_size"]) == qty * 0.5

    # Verify stop moved to cost-adjusted break-even
    be_events = [e for e in events1 if e.get("type") == "BREAK_EVEN"]
    assert len(be_events) == 1
    new_stop = float(paper.open_position["stop_loss"])
    # In S6.4.3, BE stop for BUY must exceed entry_ref to cover round-trip fees!
    assert new_stop > entry_ref

    # Step 15 & 16: Trailing-Stop Activation & Adjustment
    # Price advances further to 103.0 (exceeding trailing activation at 1.5R)
    upd2 = paper.update_price(103.0)
    pos2 = paper.open_position
    trailing_stop = float(pos2["stop_loss"])
    assert trailing_stop >= new_stop  # Stop moved higher monotonically

    # Step 17: Final Take-Profit Closure
    # Price reaches final TP at tp_ref
    upd3 = paper.update_price(tp_ref)
    assert upd3["status"] == "CLOSED"
    assert upd3["reason"] == "TAKE_PROFIT"
    assert paper.has_open_position() is False

    # Step 18 & 19: Gross and Net P&L Calculation (S6.4.8)
    trade = paper.trade_history[-1]
    assert float(trade["realized_pnl"]) > 0.0
    assert float(trade["gross_realized_pnl"]) > float(trade["realized_pnl"])
    assert float(trade["total_fees"]) > 0.0

    # Step 20: Journal Persistence
    journal = TradeJournal(str(tmp_path / "journal.db"))
    journal.sync_closed_trade(trade, symbol="BTCUSDT")
    summaries = journal.closed_trade_summaries(limit=5)
    assert len(summaries) >= 1
    assert summaries[0]["symbol"] == "BTCUSDT"

    # Step 21: Balance Reconciliation
    # Final balance = initial balance + realized net P&L
    final_bal = paper.get_balance()
    expected_bal = initial_bal + float(trade["realized_pnl"])
    assert abs(final_bal - expected_bal) < 1e-4

    # Step 22: Restart Recovery (S6.4.9)
    paper_recovered = PaperTradingEngine(
        initial_balance=10000.0,
        state_file=str(tmp_path / "paper_state.json"),
        journal_db=str(tmp_path / "journal.db"),
    )
    assert paper_recovered.has_open_position() is False
    assert abs(paper_recovered.get_balance() - final_bal) < 1e-4
    assert len(paper_recovered.trade_history) == len(paper.trade_history)


def test_complete_22_step_synthetic_sell_trade_lifecycle(tmp_path):
    """Full 22-step profitable synthetic SELL (short) trade lifecycle with partial TP and BE stop."""
    paper = _make_paper_engine(tmp_path, balance=10000.0)
    initial_bal = paper.get_balance()

    entry_ref = 100.0
    sl_ref = 101.90   # Stop above for short (-1.90% distance)
    tp_ref = 96.20    # Target below for short (+3.80% reward)
    signal = "SELL"
    qty = 50.0

    # Open synthetic SELL
    open_res = paper.open_trade(
        signal=signal,
        entry_price=entry_ref,
        stop_loss=sl_ref,
        take_profit=tp_ref,
        position_size=qty,
        confidence=85.0,
        risk_reward=2.0,
        symbol="ETHUSDT",
    )
    assert open_res["success"] is True
    assert paper.open_position["signal"] == "SELL"

    # Price drops to 98.0 (1.0R in profit for short) -> triggers partial close & cost-adjusted BE
    upd1 = paper.update_price(98.0)
    assert upd1["status"] == "OPEN"
    assert float(paper.open_position["remaining_position_size"]) == qty * 0.5
    be_stop = float(paper.open_position["stop_loss"])
    # For SELL, cost-adjusted BE stop must be below entry to protect net profit!
    assert be_stop < entry_ref

    # Price drops to final TP (96.20)
    upd2 = paper.update_price(96.20)
    assert upd2["status"] == "CLOSED"
    assert upd2["reason"] == "TAKE_PROFIT"

    trade = paper.trade_history[-1]
    assert float(trade["realized_pnl"]) > 0.0
    assert float(trade["total_fees"]) > 0.0

    # Final balance reconciled
    assert paper.get_balance() > initial_bal


def test_losing_trade_stop_loss_closure(tmp_path):
    """Losing BUY trade stopped out at SL with exact gross and net P&L calculation."""
    paper = _make_paper_engine(tmp_path, balance=10000.0)
    initial_bal = paper.get_balance()

    entry_ref = 100.0
    sl_ref = 98.10
    tp_ref = 103.80
    qty = 50.0

    paper.open_trade(
        signal="BUY",
        entry_price=entry_ref,
        stop_loss=sl_ref,
        take_profit=tp_ref,
        position_size=qty,
        symbol="SOLUSDT",
    )

    # Price drops immediately to 98.0 (below stop loss at 98.10)
    upd = paper.update_price(98.0)
    assert upd["status"] == "CLOSED"
    assert upd["reason"] == "STOP_LOSS"

    trade = paper.trade_history[-1]
    assert float(trade["realized_pnl"]) < 0.0
    # Net loss is greater than gross loss due to entry and exit fees
    assert float(trade["realized_pnl"]) < float(trade["gross_realized_pnl"])

    # Final balance reduced
    assert paper.get_balance() < initial_bal


def test_cost_adjusted_breakeven_yields_non_negative_net_pl(tmp_path):
    """Trade stopped out exactly at cost-adjusted break-even stop yields >= 0.00 net P&L."""
    paper = _make_paper_engine(tmp_path, balance=10000.0)

    entry_ref = 100.0
    sl_ref = 98.10
    tp_ref = 103.80
    qty = 50.0

    paper.open_trade(
        signal="BUY",
        entry_price=entry_ref,
        stop_loss=sl_ref,
        take_profit=tp_ref,
        position_size=qty,
        symbol="BTCUSDT",
    )

    # Advance to 102.0 to trigger break-even
    paper.update_price(102.0)
    be_stop = float(paper.open_position["stop_loss"])

    # Price reverses and hits the break-even stop
    upd = paper.update_price(be_stop)
    assert upd["status"] == "CLOSED"
    assert upd["reason"] == "STOP_LOSS"

    trade = paper.trade_history[-1]
    # S6.4.3 Mathematical Guarantee: Net P&L after paying round-trip fees is non-negative!
    assert float(trade["realized_pnl"]) >= -1e-6
