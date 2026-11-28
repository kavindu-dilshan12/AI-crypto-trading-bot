import copy
import json
import math
from pathlib import Path
import pytest

from paper_trading.engine import PaperTradingEngine
from journal.trade_journal import TradeJournal


def _make_engine(tmp_path: Path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001):
    state_file = tmp_path / "state.json"
    return PaperTradingEngine(
        initial_balance=initial_balance,
        state_file=state_file,
        trading_costs_enabled=trading_costs_enabled,
        fee_rate=fee_rate,
    )


def _read_disk_state(state_file: Path) -> dict:
    return json.loads(state_file.read_text(encoding="utf-8"))


# =====================================================================
# 1. Section 7 — Critical Continued-Process Tests (Mandatory Scenarios)
# =====================================================================

def test_continued_process_after_failed_entry(tmp_path: Path, monkeypatch):
    """Section 7 Scenario 1: Failed entry does not corrupt running engine; retry succeeds with zero fee leakage."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    state_file = engine.state_file
    disk_before = _read_disk_state(state_file)

    # 1. Inject atomic replace failure
    fail = True
    orig_replace = Path.replace

    def flaky_replace(self, target):
        if fail:
            raise OSError("Simulated disk replacement failure during open_trade")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)

    # 2. Attempt to open a position; catch exception
    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)

    # 3. Keep the SAME engine object alive and inspect state
    assert engine.has_open_position() is False
    assert engine.get_open_position() is None
    assert engine.get_balance() == 10000.0
    assert engine.trade_counter == 0
    assert engine.get_equity() == 10000.0
    assert len(engine.get_trade_history()) == 0

    # Canonical disk state was untouched
    disk_after_fail = _read_disk_state(state_file)
    assert disk_after_fail == disk_before

    # 4. Restore persistence and execute subsequent valid operation
    fail = False
    opened = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert opened["success"] is True
    assert engine.has_open_position() is True
    assert engine.trade_counter == 1
    # Entry fee: 10 * 100 * 0.001 = 1.0
    assert engine.get_balance() == 9999.0

    # 5. Reload fresh engine from canonical file and compare
    reloaded = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded.get_balance() == engine.get_balance()
    assert reloaded.trade_counter == engine.trade_counter
    assert reloaded.get_equity() == engine.get_equity()
    assert reloaded.get_open_position()["entry_fee"] == engine.get_open_position()["entry_fee"]


def test_continued_process_after_failed_partial_tp(tmp_path: Path, monkeypatch):
    """Section 7 Scenario 2: Failed partial TP does not leak balance profit or advance partial_taken."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade(
        "BUY", 100.0, 90.0, 120.0, 10.0,
        partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5
    )
    bal_after_entry = engine.get_balance()
    state_file = engine.state_file
    disk_before_tp = _read_disk_state(state_file)

    # Inject failure during partial TP price update
    fail = True
    orig_replace = Path.replace

    def flaky_replace(self, target):
        if fail:
            raise OSError("Simulated disk failure during partial TP")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)

    # 1. Price reaches partial TP target (110.0 is +1.0R); persistence fails
    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine.update_price(110.0)

    # 2. SAME engine remains consistent: partial TP was not committed
    pos = engine.get_open_position()
    assert pos["partial_taken"] is False
    assert pos["remaining_position_size"] == 10.0
    assert pos["allocated_entry_fee"] == 0.0
    assert pos["unallocated_entry_fee"] == 1.0  # (10 * 100 * 0.001)
    assert engine.get_balance() == bal_after_entry
    assert len(engine.get_trade_history()) == 0

    # Disk matches pre-partial-TP state
    assert _read_disk_state(state_file) == disk_before_tp

    # 3. Restore persistence; price update succeeds and commits partial TP
    fail = False
    update = engine.update_price(110.0)
    assert update["status"] == "OPEN"
    assert any(e["type"] == "PARTIAL_TP" for e in update["events"])

    pos_committed = engine.get_open_position()
    assert pos_committed["partial_taken"] is True
    assert pos_committed["remaining_position_size"] == 5.0
    assert pos_committed["allocated_entry_fee"] == 0.5
    assert pos_committed["unallocated_entry_fee"] == 0.5

    # 4. Compare live vs reloaded
    reloaded = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded.get_balance() == engine.get_balance()
    assert reloaded.get_open_position()["remaining_position_size"] == 5.0
    assert reloaded.get_open_position()["partial_taken"] is True


def test_continued_process_after_failed_full_close(tmp_path: Path, monkeypatch):
    """Section 7 Scenario 3: Failed close_trade keeps position open and does not append to history."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    bal_after_entry = engine.get_balance()
    state_file = engine.state_file
    disk_before_close = _read_disk_state(state_file)

    # Inject failure during manual close
    fail = True
    orig_replace = Path.replace

    def flaky_replace(self, target):
        if fail:
            raise OSError("Simulated disk error during full close")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)

    # 1. Attempt manual close
    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine.close_trade(105.0, reason="MANUAL_CLOSE")

    # 2. SAME engine remains alive: position is STILL OPEN
    assert engine.has_open_position() is True
    assert engine.get_balance() == bal_after_entry
    assert len(engine.get_trade_history()) == 0
    assert _read_disk_state(state_file) == disk_before_close

    # 3. Restore persistence and retry close
    fail = False
    closed = engine.close_trade(105.0, reason="MANUAL_CLOSE")
    assert closed["status"] == "CLOSED"
    assert engine.has_open_position() is False
    assert len(engine.get_trade_history()) == 1

    # 4. Compare live vs reloaded
    reloaded = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded.has_open_position() is False
    assert reloaded.get_balance() == engine.get_balance()
    assert len(reloaded.get_trade_history()) == 1


def test_continued_process_after_failed_stop_loss_exit(tmp_path: Path, monkeypatch):
    """Section 7 Scenario 4: Failed stop-loss exit via update_price preserves position and allows retry."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    bal_after_entry = engine.get_balance()
    state_file = engine.state_file

    fail = True
    orig_replace = Path.replace

    def flaky_replace(self, target):
        if fail:
            raise OSError("Simulated disk error during stop-loss exit")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)

    # 1. Price drops to stop loss (94.0 <= 95.0)
    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine.update_price(94.0)

    # 2. Position remains OPEN on failure
    assert engine.has_open_position() is True
    assert engine.get_balance() == bal_after_entry
    assert len(engine.get_trade_history()) == 0

    # 3. Restore persistence and retry
    fail = False
    res = engine.update_price(94.0)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "STOP_LOSS"
    assert engine.has_open_position() is False
    assert len(engine.get_trade_history()) == 1

    # 4. Verify canonical reload
    reloaded = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded.has_open_position() is False
    assert reloaded.get_balance() == engine.get_balance()


# =====================================================================
# 2. Section 6 — Deterministic Fault Points (A through F Comparisons)
# =====================================================================

def test_fault_at_temp_file_creation(tmp_path: Path, monkeypatch):
    """Fault Point: Failure creating temp file rolls back memory."""
    engine = _make_engine(tmp_path)
    orig_open = Path.open

    def fail_temp_open(self, *args, **kwargs):
        if str(self).endswith(".tmp"):
            raise PermissionError("Access denied creating tmp file")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_temp_open)

    with pytest.raises(ValueError):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    assert engine.has_open_position() is False
    assert engine.get_balance() == 10000.0


def test_fault_at_temp_file_write(tmp_path: Path, monkeypatch):
    """Fault Point: Failure writing temp file contents rolls back memory."""
    engine = _make_engine(tmp_path)

    def fail_write(self, data, *args, **kwargs):
        if str(self).endswith(".tmp"):
            raise OSError("Disk full during write_text")
        return len(data)

    monkeypatch.setattr(Path, "write_text", fail_write)

    with pytest.raises(ValueError):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    assert engine.has_open_position() is False
    assert engine.get_balance() == 10000.0


def test_fault_at_json_serialization(tmp_path: Path, monkeypatch):
    """Fault Point: Non-finite float or serialization failure rolls back memory."""
    engine = _make_engine(tmp_path)
    orig_dumps = json.dumps

    def fail_dumps(*args, **kwargs):
        raise TypeError("Object is not JSON serializable")

    monkeypatch.setattr(json, "dumps", fail_dumps)

    with pytest.raises(ValueError):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    assert engine.has_open_position() is False
    assert engine.get_balance() == 10000.0


def test_six_way_comparison_entry(tmp_path: Path, monkeypatch):
    """Section 6 comparison for entry: Live Before, Live After, Disk Before, Disk After, Reloaded, Retried."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    state_file = engine.state_file

    # A & C: State Before
    live_before = copy.deepcopy(engine._state_dict())
    disk_before = _read_disk_state(state_file)

    # Injected Failure
    fail = True
    orig_replace = Path.replace

    def flaky_replace(self, target):
        if fail:
            raise OSError("Atomic replace failure")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)

    with pytest.raises(ValueError):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)

    # B: Live State After Injected Failure
    live_after_fail = copy.deepcopy(engine._state_dict())
    assert live_after_fail == live_before

    # D: Canonical JSON After Injected Failure
    disk_after_fail = _read_disk_state(state_file)
    assert disk_after_fail == disk_before

    # E: State After Fresh Engine Reload (restore persistence so reload/init can save)
    fail = False
    reloaded_after_fail = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded_after_fail._state_dict() == live_before

    # F: State After Controlled Retry
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    reloaded_after_retry = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert engine._state_dict() == reloaded_after_retry._state_dict()
    assert engine.get_balance() == 9999.0


# =====================================================================
# 3. Section 5 — 17 Mandatory Operations Coverage
# =====================================================================

def test_op01_new_buy_position_with_commission(tmp_path: Path, monkeypatch):
    """Op 1: BUY entry commission debited only on successful commit."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert engine.get_balance() == 10000.0
    assert engine.has_open_position() is False


def test_op02_new_sell_position_with_commission(tmp_path: Path, monkeypatch):
    """Op 2: Synthetic SELL entry commission debited only on successful commit."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.open_trade("SELL", 100.0, 105.0, 90.0, 10.0)
    assert engine.get_balance() == 10000.0
    assert engine.has_open_position() is False


def test_op03_new_zero_cost_position(tmp_path: Path, monkeypatch):
    """Op 3: Zero-cost position creation failure rolls back balance and position."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=False)
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert engine.get_balance() == 10000.0
    assert engine.has_open_position() is False


def test_op04_rejected_entry(tmp_path: Path):
    """Op 4: Rejected entry causes no mutation and no disk write."""
    engine = _make_engine(tmp_path)
    res = engine.open_trade("BUY", 100.0, 105.0, 90.0, 10.0)  # Invalid levels for BUY
    assert res["success"] is False
    assert engine.has_open_position() is False
    assert engine.trade_counter == 0


def test_op05_full_profitable_close(tmp_path: Path, monkeypatch):
    """Op 5: Profitable close failure does not credit profit or clear position."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    bal_after_open = engine.get_balance()

    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.close_trade(115.0)

    assert engine.has_open_position() is True
    assert engine.get_balance() == bal_after_open
    assert len(engine.get_trade_history()) == 0


def test_op06_full_losing_close(tmp_path: Path, monkeypatch):
    """Op 6: Losing close failure does not debit loss or clear position."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    bal_after_open = engine.get_balance()

    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.close_trade(92.0)

    assert engine.has_open_position() is True
    assert engine.get_balance() == bal_after_open
    assert len(engine.get_trade_history()) == 0


def test_op07_partial_tp(tmp_path: Path, monkeypatch):
    """Op 7: Partial TP persistence failure preserves full remaining size."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5)

    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.update_price(110.0)

    pos = engine.get_open_position()
    assert pos["partial_taken"] is False
    assert pos["remaining_position_size"] == 10.0


def test_op08_partial_tp_followed_by_stop(tmp_path: Path, monkeypatch):
    """Op 8: Partial TP succeeds; subsequent stop close fails and rolls back only the stop close."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5)

    # 1. Partial TP succeeds
    engine.update_price(110.0)
    bal_after_tp = engine.get_balance()
    assert engine.get_open_position()["remaining_position_size"] == 5.0

    # 2. Stop close fails
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.update_price(88.0)

    # Position remains open with 5.0 remaining size; partial TP remains committed
    assert engine.has_open_position() is True
    assert engine.get_open_position()["remaining_position_size"] == 5.0
    assert engine.get_balance() == bal_after_tp
    assert len(engine.get_trade_history()) == 0


def test_op09_partial_tp_followed_by_final_tp(tmp_path: Path, monkeypatch):
    """Op 9: Partial TP succeeds; subsequent final TP close fails and rolls back only the final close."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5)

    # 1. Partial TP succeeds
    engine.update_price(110.0)
    bal_after_tp = engine.get_balance()

    # 2. Final TP close fails
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.update_price(120.0)

    # Position remains open with 5.0 remaining size
    assert engine.has_open_position() is True
    assert engine.get_open_position()["remaining_position_size"] == 5.0
    assert engine.get_balance() == bal_after_tp
    assert len(engine.get_trade_history()) == 0


def test_op10_break_even_exit(tmp_path: Path, monkeypatch):
    """Op 10: Break-even stop exit failure preserves open position."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)

    # Advance to BE
    engine.update_price(110.0)
    assert engine.get_open_position()["break_even_activated"] is True
    # Under S6.4.3, stop is moved to cost-adjusted break-even to recover remaining leg entry fee & exit commission:
    # (entry_fill + allocated_entry_fee) / (1 - fee_rate) = (100.0 + 0.1) / (1 - 0.001) = 100.2002002
    assert engine.get_open_position()["stop_loss"] == pytest.approx(100.1 / 0.999, rel=1e-6)
    bal_before = engine.get_balance()

    # Exit at BE fails
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.update_price(99.0)

    assert engine.has_open_position() is True
    assert engine.get_balance() == bal_before
    assert len(engine.get_trade_history()) == 0


def test_op11_trailing_stop_exit(tmp_path: Path, monkeypatch):
    """Op 11: Trailing stop exit failure preserves open position."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 130.0, 10.0, trailing_stop_enabled=True, trailing_trigger_r=1.5, trailing_distance_r=0.5)

    # Trigger trailing stop
    engine.update_price(116.0)
    assert engine.get_open_position()["trailing_activated"] is True
    bal_before = engine.get_balance()

    # Drop to trailing stop triggers close, but persistence fails
    stop_level = engine.get_open_position()["stop_loss"]
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.update_price(stop_level - 1.0)

    assert engine.has_open_position() is True
    assert engine.get_balance() == bal_before
    assert len(engine.get_trade_history()) == 0


def test_op12_adverse_gap_through_stop_exit(tmp_path: Path, monkeypatch):
    """Op 12: Adverse gap fill through stop failure rolls back exit completely."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    bal_before = engine.get_balance()

    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    # Price severely gaps to 80.0
    with pytest.raises(ValueError):
        engine.update_price(80.0)

    assert engine.has_open_position() is True
    assert engine.get_balance() == bal_before
    assert len(engine.get_trade_history()) == 0


def test_op13_historical_candle_processing(tmp_path: Path, monkeypatch):
    """Op 13: Historical candle processing failure rolls back candle mutations."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    pos_before = copy.deepcopy(engine.get_open_position())

    candle = {"Open": 101.0, "High": 105.0, "Low": 100.5, "Close": 104.0, "Close Time": "2026-03-01T12:00:00Z"}
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))

    with pytest.raises(ValueError):
        engine.process_candle(candle)

    pos_after = engine.get_open_position()
    assert pos_after["current_price"] == pos_before["current_price"]
    assert pos_after["last_processed_candle_time"] == pos_before["last_processed_candle_time"]
    assert pos_after["reconciliation_count"] == 0


def test_op14_duplicate_candle_replay(tmp_path: Path):
    """Op 14: Duplicate candle is skipped idempotently without state mutation."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    candle = {"Open": 101.0, "High": 105.0, "Low": 100.5, "Close": 104.0, "Close Time": "2026-03-01T12:00:00Z"}

    res1 = engine.process_candle(candle)
    assert res1["status"] == "OPEN"
    bal_after = engine.get_balance()

    # Replay same candle
    res2 = engine.process_candle(candle)
    assert res2["reason"] == "DUPLICATE_CANDLE_SKIPPED"
    assert engine.get_balance() == bal_after


def test_op15_out_of_order_candle_replay(tmp_path: Path):
    """Op 15: Out-of-order candle is skipped without mutation."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    c2 = {"Open": 102.0, "High": 106.0, "Low": 101.5, "Close": 105.0, "Close Time": "2026-03-01T12:01:00Z"}
    c1 = {"Open": 101.0, "High": 105.0, "Low": 100.5, "Close": 104.0, "Close Time": "2026-03-01T12:00:00Z"}

    engine.process_candle(c2)
    res_older = engine.process_candle(c1)
    assert res_older["reason"] == "OUT_OF_ORDER_CANDLE_SKIPPED"


def test_op16_existing_shadow_reconciliation_commit(tmp_path: Path, monkeypatch):
    """Op 16: Shadow reconciliation commit failure leaves live engine memory untouched."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    live_bal_before = engine.get_balance()

    shadow = engine.clone_shadow()
    shadow.close_trade(105.0)

    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Disk write error")))

    with pytest.raises(RuntimeError, match="Shadow commit failed during atomic disk replacement"):
        engine.commit_shadow(shadow)

    assert engine.get_balance() == live_bal_before
    assert engine.has_open_position() is True


def test_op17_coverage_metadata_and_gap_persistence(tmp_path: Path, monkeypatch):
    """Op 17: Failed gap persistence or fidelity update rolls back uncertainty fields."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)

    # 1. record_unverified_gap failure rolls back gap intervals and taint
    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Fail")))
    with pytest.raises(ValueError):
        engine.record_unverified_gap("2026-03-01T12:00:00Z", "2026-03-01T12:02:00Z", reason="TEST_GAP")

    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is False
    assert pos["coverage_status"] == "POLL_SAMPLED"
    assert len(pos["unverified_intervals"]) == 0

    # 2. set_coverage_fidelity failure rolls back fidelity
    with pytest.raises(ValueError):
        engine.set_coverage_fidelity("BAR_EXTREMA_APPROXIMATE")

    pos = engine.get_open_position()
    assert pos["coverage_fidelity"] == "DISCRETE_SAMPLED"


# =====================================================================
# 4. Section 8 & 9 — Fee Conservation and Journal Boundaries
# =====================================================================

def test_commission_exact_conservation_full_cycle(tmp_path: Path):
    """Section 8: final_balance - starting_balance == total_gross_pnl - total_fees == total_net_pnl."""
    starting_balance = 10000.0
    engine = _make_engine(tmp_path, initial_balance=starting_balance, trading_costs_enabled=True, fee_rate=0.001)

    # BUY 10 BTC at 100.0 -> Entry fee = 10 * 100 * 0.001 = 1.0 USDT
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5)

    # Partial TP at 110.0 (5 BTC) -> Exit fee = 5 * 110 * 0.001 = 0.55 USDT
    # Leg gross P&L = 5 * 10 = +50.0 USDT
    engine.update_price(110.0)

    # Final close at 115.0 (5 BTC) -> Exit fee = 5 * 115 * 0.001 = 0.575 USDT
    # Leg gross P&L = 5 * 15 = +75.0 USDT
    closed = engine.close_trade(115.0)

    trade = closed["trade"]
    expected_entry_fee = 1.0
    expected_exit_fees = 0.55 + 0.575  # 1.125
    expected_total_fees = 2.125
    expected_gross_pnl = 50.0 + 75.0  # 125.0
    expected_net_pnl = 125.0 - 2.125  # 122.875

    final_balance = engine.get_balance()
    assert round(trade["entry_fee"], 8) == expected_entry_fee
    assert round(trade["exit_fee"], 8) == expected_exit_fees
    assert round(trade["total_fees"], 8) == expected_total_fees
    assert round(trade["gross_realized_pnl"], 8) == expected_gross_pnl
    assert round(trade["net_realized_pnl"], 8) == expected_net_pnl

    # Strict conservation:
    assert round(final_balance - starting_balance, 8) == round(expected_gross_pnl - expected_total_fees, 8)
    assert round(final_balance - starting_balance, 8) == round(expected_net_pnl, 8)


def test_post_commit_journal_failure_does_not_reverse_trade(tmp_path: Path, monkeypatch):
    """Section 9: Journal logging failure after canonical disk commit does not roll back the trade."""
    journal = TradeJournal(
        db_path=tmp_path / "journal.db",
        trades_csv=tmp_path / "trades.csv",
        signals_csv=tmp_path / "signals.csv",
    )
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)

    opened = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert opened["success"] is True

    # Simulate CSV disk append failure
    def fail_csv_append(*args, **kwargs):
        raise IOError("Journal disk full during CSV append")

    monkeypatch.setattr(journal, "_append_csv", fail_csv_append)

    # In main.py, _safe_log_trade catches journal errors as warnings
    for event in opened.get("events", []):
        try:
            journal.log_trade_event(event, position=opened["position"], balance=engine.get_balance())
        except Exception:
            pass  # Treated as non-fatal warning

    # The canonical trade remains committed in engine memory and on disk
    assert engine.has_open_position() is True
    reloaded = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded.has_open_position() is True
    assert reloaded.get_balance() == engine.get_balance()


def test_no_journal_event_emitted_on_pre_commit_failure(tmp_path: Path, monkeypatch):
    """Section 9: When canonical commit fails before replacement, no journal event is emitted."""
    journal = TradeJournal(
        db_path=tmp_path / "journal.db",
        trades_csv=tmp_path / "trades.csv",
        signals_csv=tmp_path / "signals.csv",
    )
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)

    monkeypatch.setattr(Path, "replace", lambda s, t: (_ for _ in ()).throw(OSError("Disk failure")))

    events_logged = []
    try:
        opened = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
        events_logged.extend(opened.get("events", []))
    except Exception:
        pass

    assert len(events_logged) == 0
    assert len(journal.recent_trade_events()) == 0
    assert len(journal.closed_trade_summaries()) == 0


def test_post_commit_failure_never_rolls_back_memory(tmp_path: Path):
    """Section 3.C: Post-commit failure must never roll back memory to an older snapshot."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    state_file = engine.state_file

    # Simulate an error occurring AFTER atomic replace has succeeded
    with pytest.raises(RuntimeError, match="Post-commit runtime error"):
        with engine._atomic_transition():
            engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
            # Disk is now committed; inject simulated post-commit failure
            raise RuntimeError("Post-commit runtime error")

    # In-memory engine must NOT be rolled back to pre-open state!
    # Canonical state file on disk has the open trade, and engine memory matches it.
    assert engine.has_open_position() is True
    assert engine.get_balance() == 9999.0
    disk_data = _read_disk_state(state_file)
    assert disk_data["open_position"] is not None
    assert disk_data["balance"] == 9999.0


def test_six_way_comparison_partial_tp(tmp_path: Path, monkeypatch):
    """Section 6 comparison for partial TP: Live Before, Live After, Disk Before, Disk After, Reloaded, Retried."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5)
    state_file = engine.state_file

    # A & C: State Before partial TP
    live_before = copy.deepcopy(engine._state_dict())
    disk_before = _read_disk_state(state_file)

    # Injected Failure
    fail = True
    orig_replace = Path.replace

    def flaky_replace(self, target):
        if fail:
            raise OSError("Atomic replace failure during partial TP")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)

    with pytest.raises(ValueError):
        engine.update_price(110.0)

    # B: Live State After Injected Failure
    live_after_fail = copy.deepcopy(engine._state_dict())
    assert live_after_fail == live_before

    # D: Canonical JSON After Injected Failure
    disk_after_fail = _read_disk_state(state_file)
    assert disk_after_fail == disk_before

    # E: State After Fresh Engine Reload
    fail = False
    reloaded_after_fail = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded_after_fail._state_dict() == live_before

    # F: State After Controlled Retry
    engine.update_price(110.0)
    reloaded_after_retry = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert engine._state_dict() == reloaded_after_retry._state_dict()
    assert engine.get_open_position()["remaining_position_size"] == 5.0
    assert engine.get_open_position()["partial_taken"] is True


def test_six_way_comparison_full_close(tmp_path: Path, monkeypatch):
    """Section 6 comparison for full close: Live Before, Live After, Disk Before, Disk After, Reloaded, Retried."""
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    state_file = engine.state_file

    # A & C: State Before full close
    live_before = copy.deepcopy(engine._state_dict())
    disk_before = _read_disk_state(state_file)

    # Injected Failure
    fail = True
    orig_replace = Path.replace

    def flaky_replace(self, target):
        if fail:
            raise OSError("Atomic replace failure during full close")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)

    with pytest.raises(ValueError):
        engine.close_trade(105.0)

    # B: Live State After Injected Failure
    live_after_fail = copy.deepcopy(engine._state_dict())
    assert live_after_fail == live_before

    # D: Canonical JSON After Injected Failure
    disk_after_fail = _read_disk_state(state_file)
    assert disk_after_fail == disk_before

    # E: State After Fresh Engine Reload
    fail = False
    reloaded_after_fail = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded_after_fail._state_dict() == live_before

    # F: State After Controlled Retry
    engine.close_trade(105.0)
    reloaded_after_retry = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert engine._state_dict() == reloaded_after_retry._state_dict()
    assert engine.has_open_position() is False
    assert len(engine.get_trade_history()) == 1


def test_post_commit_sqlite_sync_failure_does_not_reverse_trade(tmp_path: Path, monkeypatch):
    """Section 9: SQLite mirror failure after canonical commit does not roll back the trade."""
    journal = TradeJournal(
        db_path=tmp_path / "journal.db",
        trades_csv=tmp_path / "trades.csv",
        signals_csv=tmp_path / "signals.csv",
    )
    engine = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)

    opened = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    closed = engine.close_trade(105.0)
    assert closed["status"] == "CLOSED"

    # Simulate SQLite connection failure during sync_closed_trade
    def fail_connect():
        raise IOError("SQLite lock error")

    monkeypatch.setattr(journal, "_connect", fail_connect)

    try:
        journal.sync_closed_trade(closed["trade"])
    except Exception:
        pass  # Non-fatal mirror warning

    # The canonical trade remains committed in engine memory and on disk
    assert engine.has_open_position() is False
    assert len(engine.get_trade_history()) == 1
    reloaded = _make_engine(tmp_path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    assert reloaded.has_open_position() is False
    assert len(reloaded.get_trade_history()) == 1
    assert reloaded.get_balance() == engine.get_balance()


def test_in_memory_only_engine_operates_without_disk_safety():
    """Preserve existing in-memory-only test engines where state_file=None."""
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=None, trading_costs_enabled=True, fee_rate=0.001)
    assert engine.state_file is None

    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    assert res["success"] is True
    assert engine.has_open_position() is True
    assert engine.get_balance() == 9999.9  # 1.0 * 100 * 0.001 = 0.1 fee

    upd = engine.update_price(105.0)
    assert upd["status"] == "OPEN"

    cls = engine.close_trade(108.0)
    assert cls["status"] == "CLOSED"
    assert engine.has_open_position() is False
    assert len(engine.get_trade_history()) == 1

