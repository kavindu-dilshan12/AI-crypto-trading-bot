"""Network-free tests: multi-coin ranking, PAPER entry/exit, alerts, restart safety."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from multi_coin.watchlist import parse_symbols
from multi_coin.selection import rank_candidates, build_paper_plan
from multi_coin.telegram import TelegramOutbox
from paper_trading.engine import PaperTradingEngine


def _rules():
    return {"step": Decimal("0.001"), "tick": Decimal("0.01"),
            "min_qty": Decimal("0.001"), "min_notional": Decimal("5")}


def _row(symbol, signal, conf, fresh=True, score=100):
    return {"symbol": symbol, "data_fresh": fresh,
            "decision": {"signal": signal, "confidence": conf, "reason": "test"},
            "market": {"total": score, "close": 3000.0, "atr": 30.0},
            "latest_primary_close": pd.Timestamp("2026-11-22T00:00:00Z"),
            "advanced": {"signal": "HOLD"}, "fundamental": {"mode": "OBSERVE"}}


def test_watchlist_validation():
    assert parse_symbols("btcusdt, ETHUSDT") == ("BTCUSDT", "ETHUSDT")
    for invalid in ("", "BTCUSDT,BTCUSDT", "BTCUSD", "BTCUSDT;ETHUSDT", ",".join(["A"+str(i)+"USDT" for i in range(9)])):
        with pytest.raises(ValueError):
            parse_symbols(invalid)


def test_rank_only_fresh_and_eligible_and_best_confidence():
    rows = [_row("BTCUSDT", "BUY", 84), _row("ETHUSDT", "SELL", 96),
            _row("SOLUSDT", "BUY", 100, fresh=False), _row("BNBUSDT", "HOLD", 100)]
    assert [x["symbol"] for x in rank_candidates(rows, allow_short=True)] == ["ETHUSDT", "BTCUSDT"]
    assert [x["symbol"] for x in rank_candidates(rows, allow_short=False)] == ["BTCUSDT"]


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_paper_symbol_and_cost_aware_risk(tmp_path, side):
    paper = PaperTradingEngine(initial_balance=10000, state_file=tmp_path / "paper.json",
                               allow_synthetic_sell=True, trading_costs_enabled=True, fee_rate=0.001,
                               spread_enabled=True, spread_bps=5,
                               slippage_enabled=True, slippage_bps=5)
    plan = build_paper_plan("ETHUSDT", side, 95, 3000, 10000, paper, _rules(), 2.0, 2.0)
    result = paper.open_trade(side, plan["entry"], plan["stop_loss"], plan["take_profit"],
                              plan["position_size"], confidence=95, risk_reward=plan["risk_reward"],
                              symbol="ETHUSDT")
    assert result["success"], result["reason"]
    assert paper.get_open_position()["symbol"] == "ETHUSDT"
    assert plan["position_size"] * 3000 <= 10000
    if side == "BUY":
        assert plan["stop_loss"] < plan["entry"] < plan["take_profit"]
    else:
        assert plan["take_profit"] < plan["entry"] < plan["stop_loss"]
    price = plan["take_profit"] * (1.05 if side == "BUY" else 0.95)
    closed = paper.update_price(price)
    assert closed["status"] == "CLOSED"
    assert closed["trade"]["symbol"] == "ETHUSDT"


def test_unknown_paper_symbol_rejected(tmp_path):
    p = PaperTradingEngine(10000, state_file=tmp_path / "p.json", allow_synthetic_sell=True)
    result = p.open_trade("BUY", 100, 98, 104, 1, symbol="../../data")
    assert not result["success"]
    assert not p.has_open_position()


def test_telegram_persistent_retry_and_dedupe(tmp_path):
    calls = []
    class Response:
        status_code = 200
        def json(self): return {"ok": True}
    def sender(url, *, json, timeout):
        calls.append((url, json, timeout))
        if len(calls) == 1:
            raise RuntimeError("offline")
        return Response()
    path = tmp_path / "outbox.json"
    bot = TelegramOutbox(path, token="FAKE_TEST_TOKEN", chat_id="fake_chat", sender=sender)
    assert bot.queue("evt-1", "Paper alert")
    assert not bot.queue("evt-1", "Paper alert")
    assert bot.flush(now=100) == 0
    assert bot.flush(now=101) == 0
    assert bot.flush(now=200) == 1
    restarted = TelegramOutbox(path, token="FAKE_TEST_TOKEN", chat_id="fake_chat", sender=sender)
    assert not restarted.queue("evt-1", "duplicate")
    assert not restarted.state["pending"]
    assert "FAKE_TEST_TOKEN" not in path.read_text()


def test_fail_safe_session_directory(tmp_path):
    from run_multi_coin import _safe_session_directory
    symbols = ("BTCUSDT", "ETHUSDT")
    target = tmp_path / "fresh"
    path = _safe_session_directory(str(target), resume=False, symbols=symbols, short=False)
    assert (path / "session_config.json").exists()
    with pytest.raises(ValueError):
        _safe_session_directory(str(target), resume=False, symbols=symbols, short=False)
    assert _safe_session_directory(str(target), resume=True, symbols=symbols, short=False) == path
    with pytest.raises(ValueError):
        _safe_session_directory(str(target), resume=True, symbols=symbols, short=True)
    with pytest.raises(ValueError):
        _safe_session_directory(str(tmp_path / "data_pilot"), resume=False, symbols=symbols, short=False)


def test_end_to_end_best_coin_paper_entry_and_telegram(tmp_path, monkeypatch):
    import multi_coin.runner as r
    monkeypatch.setattr(r, "FUNDAMENTAL_ENABLED", False)
    monkeypatch.setattr(r, "REQUIRED_SIGNAL_CYCLES", 2)
    monkeypatch.setattr(r, "reconcile_open_position", lambda *a, **k: {"status": "NOT_NEEDED"})
    monkeypatch.setattr(r, "check_and_record_reconciliation_latency_gap", lambda *a, **k: True)
    clock = [1000.0]
    price = {"BTCUSDT": 60000.0, "ETHUSDT": 3000.0}
    sent = []
    class Response:
        status_code = 200
        def json(self): return {"ok": True}
    def sender(url, *, json, timeout):
        sent.append(json["text"])
        return Response()
    notifier = TelegramOutbox(tmp_path / "outbox.json", token="fake", chat_id="fake", sender=sender)
    runner = r.MultiCoinPaperRunner(directory=tmp_path, symbols=("BTCUSDT", "ETHUSDT"),
                                    allow_short=True, telegram=notifier,
                                    price_fetcher=lambda symbol: price[symbol],
                                    candle_fetcher=lambda symbol: {"5m": pd.DataFrame([{
                                        "Close": 3100, "EMA20": 3000, "MACD": 3, "MACD_SIGNAL": 2}]),
                                        "15m": pd.DataFrame([{
                                        "Close": 3100, "EMA20": 3000, "MACD": 3, "MACD_SIGNAL": 2}])},
                                    rules_fetcher=lambda symbol: _rules(),
                                    clock=lambda: clock[0])
    monkeypatch.setattr(r, "run_analysis", lambda **kw: _row("ignored", "BUY", 95 if price["ETHUSDT"] == 3000 else 95))
    # Ensure selection confidence differs per symbol by mapping candle identity.
    def fake_analysis(**kw):
        # BTC first scan has lower score; ETH second.
        return _row("ignored", "BUY", 95 if calls[0] == "ETHUSDT" else 85)
    calls = ["BTCUSDT"]
    def candle(symbol):
        calls[0] = symbol
        return {"5m": pd.DataFrame([{"Close": 3100, "EMA20": 3000, "MACD": 3, "MACD_SIGNAL": 2}]),
                "15m": pd.DataFrame([{"Close": 3100, "EMA20": 3000, "MACD": 3, "MACD_SIGNAL": 2}])}
    runner.candle_fetcher = candle
    monkeypatch.setattr(r, "run_analysis", fake_analysis)
    runner.initialize()
    try:
        runner.tick(now=1000)
        assert runner.pending is None
        runner.tick(now=1061)
        assert runner.pending["symbol"] == "ETHUSDT"
        assert any("CONFIRMED SIGNAL" in x and "ETHUSDT" in x for x in sent)
        price["ETHUSDT"] = 3005.0
        runner.tick(now=1062)
        assert runner.paper.has_open_position()
        assert runner.paper.get_open_position()["symbol"] == "ETHUSDT"
        assert any("PAPER TRADE OPENED" in x for x in sent)
        price["ETHUSDT"] = 3300.0
        runner.tick(now=1063)
        assert not runner.paper.has_open_position()
        assert any("PAPER TRADE CLOSED" in x for x in sent)
        assert runner.paper.get_trade_history()[-1]["symbol"] == "ETHUSDT"
    finally:
        runner.close()


def test_original_analysis_pipeline_accepts_independent_symbol_frames():
    """Actual S6.3 technical/advanced/strategy pipeline runs on non-BTC OHLCV."""
    from config.settings import DATA_TIMEFRAMES
    from indicators.engine import calculate_all
    from main import run_analysis
    freq = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min",
            "1h": "1h", "2h": "2h", "4h": "4h", "1d": "1d", "1w": "7d", "1M": "30d"}
    frames = {}
    for tf in DATA_TIMEFRAMES:
        t = pd.date_range(end=pd.Timestamp.now(tz="UTC") - pd.to_timedelta(2, unit="h"),
                          periods=320, freq=freq[tf])
        closes = [2500 + i * 1.5 for i in range(320)]
        frames[tf] = calculate_all(pd.DataFrame({
            "Open Time": t, "Open": [v - 1 for v in closes],
            "High": [v + 2 for v in closes], "Low": [v - 2 for v in closes],
            "Close": closes, "Volume": [1000.0] * 320,
        }))
    result = run_analysis(refresh=False, fundamental={"mode": "OBSERVE", "signal": "HOLD"},
                          mtf_data_override=frames)
    assert result["data_fresh"]
    assert result["decision"]["signal"] in {"BUY", "SELL", "HOLD"}
    assert "advanced" in result and "strategy" in result and "market" in result


def test_minimum_notional_fail_closed(tmp_path):
    paper = PaperTradingEngine(10000, state_file=tmp_path / "p.json", allow_synthetic_sell=True)
    rules = _rules()
    rules["min_notional"] = Decimal("1000000")
    with pytest.raises(ValueError, match="minimum notional"):
        build_paper_plan("ETHUSDT", "BUY", 95, 3000, 10000, paper, rules, 2.0, 2.0)


def test_end_to_end_sell_short_with_both_optins(tmp_path, monkeypatch):
    import multi_coin.runner as r
    monkeypatch.setattr(r, "FUNDAMENTAL_ENABLED", False)
    monkeypatch.setattr(r, "REQUIRED_SIGNAL_CYCLES", 2)
    monkeypatch.setattr(r, "reconcile_open_position", lambda *a, **k: {"status": "NOT_NEEDED"})
    monkeypatch.setattr(r, "check_and_record_reconciliation_latency_gap", lambda *a, **k: True)
    clock = [1000.0]
    price = {"BTCUSDT": 60000.0, "ETHUSDT": 3000.0}
    sent = []
    class Response:
        status_code = 200
        def json(self): return {"ok": True}
    def sender(url, *, json, timeout):
        sent.append(json["text"])
        return Response()
    notifier = TelegramOutbox(tmp_path / "outbox.json", token="fake", chat_id="fake", sender=sender)
    runner = r.MultiCoinPaperRunner(directory=tmp_path, symbols=("BTCUSDT", "ETHUSDT"),
                                    allow_short=True, telegram=notifier,
                                    price_fetcher=lambda symbol: price[symbol],
                                    candle_fetcher=lambda symbol: {
                                        "5m": pd.DataFrame([{"Close": 2900, "EMA20": 3000, "MACD": 1, "MACD_SIGNAL": 2}]),
                                        "15m": pd.DataFrame([{"Close": 2900, "EMA20": 3000, "MACD": 1, "MACD_SIGNAL": 2}])},
                                    rules_fetcher=lambda symbol: _rules(),
                                    clock=lambda: clock[0])
    calls = ["BTCUSDT"]
    def candle(symbol):
        calls[0] = symbol
        return {
            "5m": pd.DataFrame([{"Close": 2900, "EMA20": 3000, "MACD": 1, "MACD_SIGNAL": 2}]),
            "15m": pd.DataFrame([{"Close": 2900, "EMA20": 3000, "MACD": 1, "MACD_SIGNAL": 2}])}
    runner.candle_fetcher = candle
    monkeypatch.setattr(r, "run_analysis", lambda **kw: _row(calls[0], "SELL", 95 if calls[0] == "ETHUSDT" else 85))
    runner.initialize()
    try:
        runner.tick(now=1000)
        assert runner.pending is None
        runner.tick(now=1061)
        assert runner.pending["symbol"] == "ETHUSDT"
        assert runner.pending["signal"] == "SELL"
        assert any("CONFIRMED SIGNAL" in x and "SELL" in x and "ETHUSDT" in x for x in sent)

        # Price in retest zone (3000): retest_seen is already True and alert emitted
        assert runner.pending["retest_seen"] is True
        assert any("PENDING RETEST REACHED" in x and "ETHUSDT" in x for x in sent)

        # Price turns down to confirmation: <= anchor - 0.05*atr = 2998.5 -> 2995.0
        price["ETHUSDT"] = 2995.0
        runner.tick(now=1062)
        assert runner.paper.has_open_position()
        pos = runner.paper.get_open_position()
        assert pos["symbol"] == "ETHUSDT" and pos["signal"] == "SELL"
        assert any("PAPER TRADE OPENED" in x and "SELL" in x for x in sent)

        # Take profit hit: price drops below TP
        price["ETHUSDT"] = pos["take_profit"] - 10.0
        runner.tick(now=1063)
        assert not runner.paper.has_open_position()
        assert any("PAPER TRADE CLOSED" in x and "SELL" in x for x in sent)
        last_trade = runner.paper.get_trade_history()[-1]
        assert last_trade["close_reason"] == "TAKE_PROFIT"
        assert last_trade["realized_pnl"] > 0
    finally:
        runner.close()


def test_sell_signal_and_retest_alert_emitted_when_short_is_off(tmp_path, monkeypatch):
    import multi_coin.runner as r
    monkeypatch.setattr(r, "FUNDAMENTAL_ENABLED", False)
    monkeypatch.setattr(r, "REQUIRED_SIGNAL_CYCLES", 2)
    monkeypatch.setattr(r, "reconcile_open_position", lambda *a, **k: {"status": "NOT_NEEDED"})
    monkeypatch.setattr(r, "check_and_record_reconciliation_latency_gap", lambda *a, **k: True)
    clock = [1000.0]
    price = {"BTCUSDT": 60000.0, "ETHUSDT": 3000.0}
    sent = []
    class Response:
        status_code = 200
        def json(self): return {"ok": True}
    def sender(url, *, json, timeout):
        sent.append(json["text"])
        return Response()
    notifier = TelegramOutbox(tmp_path / "outbox.json", token="fake", chat_id="fake", sender=sender)
    # Runner initialized with allow_short=False (SHORT opt-in OFF)
    runner = r.MultiCoinPaperRunner(directory=tmp_path, symbols=("BTCUSDT", "ETHUSDT"),
                                    allow_short=False, telegram=notifier,
                                    price_fetcher=lambda symbol: price[symbol],
                                    rules_fetcher=lambda symbol: _rules(),
                                    clock=lambda: clock[0])
    calls = ["BTCUSDT"]
    def candle(symbol):
        calls[0] = symbol
        return {
            "5m": pd.DataFrame([{"Close": 2900, "EMA20": 3000, "MACD": 1, "MACD_SIGNAL": 2}]),
            "15m": pd.DataFrame([{"Close": 2900, "EMA20": 3000, "MACD": 1, "MACD_SIGNAL": 2}])}
    runner.candle_fetcher = candle
    monkeypatch.setattr(r, "run_analysis", lambda **kw: _row(calls[0], "SELL", 95 if calls[0] == "ETHUSDT" else 85))
    runner.initialize()
    try:
        runner.tick(now=1000)
        runner.tick(now=1061)
        # SELL signal IS detected and alerted even though SHORT is OFF
        assert runner.pending is not None
        assert runner.pending["signal"] == "SELL"
        assert any("CONFIRMED SIGNAL" in x and "SELL" in x for x in sent)

        # Retest alert IS emitted
        assert runner.pending["retest_seen"] is True
        assert any("PENDING RETEST REACHED" in x for x in sent)

        # When confirmation price arrives, execution is BLOCKED and notification sent
        price["ETHUSDT"] = 2995.0
        runner.tick(now=1062)
        assert not runner.paper.has_open_position()
        assert runner.pending is None
        assert any("PAPER SHORT BLOCKED" in x for x in sent)
    finally:
        runner.close()


def test_symmetric_ranking_parity():
    # Parity: highest confidence wins regardless of BUY or SELL
    rows1 = [_row("BTCUSDT", "BUY", 82), _row("ETHUSDT", "SELL", 94)]
    ranked1 = rank_candidates(rows1, allow_short=True)
    assert ranked1[0]["symbol"] == "ETHUSDT" and ranked1[0]["decision"]["signal"] == "SELL"

    rows2 = [_row("BTCUSDT", "BUY", 96), _row("ETHUSDT", "SELL", 88)]
    ranked2 = rank_candidates(rows2, allow_short=True)
    assert ranked2[0]["symbol"] == "BTCUSDT" and ranked2[0]["decision"]["signal"] == "BUY"


def test_hold_never_creates_pending_or_trade(tmp_path, monkeypatch):
    import multi_coin.runner as r
    monkeypatch.setattr(r, "FUNDAMENTAL_ENABLED", False)
    runner = r.MultiCoinPaperRunner(directory=tmp_path, symbols=("BTCUSDT", "ETHUSDT"),
                                    allow_short=True, telegram=TelegramOutbox(tmp_path / "o.json", token="fake", chat_id="fake", enabled=False),
                                    price_fetcher=lambda s: 3000.0,
                                    candle_fetcher=lambda s: {"5m": pd.DataFrame(), "15m": pd.DataFrame()},
                                    rules_fetcher=lambda s: _rules())
    monkeypatch.setattr(r, "run_analysis", lambda **kw: _row("ETHUSDT", "HOLD", 95))
    runner.initialize()
    try:
        runner.tick(now=1000)
        assert runner.pending is None
        assert not runner.paper.has_open_position()
    finally:
        runner.close()
