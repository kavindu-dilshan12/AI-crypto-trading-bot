"""Deterministic offline test suite for Telegram command parsing and security validation.

Covers:
- Single coin, multiple coins
- Natural language phrases vs slash commands
- Full pairs (BTC/USDT, BTCUSDT) vs base assets (BTC, Bitcoin)
- Common crypto name resolution
- Ambiguous symbols prompt for clarification
- Binance catalog validation (rejection of inactive/delisted symbols)
- Security: Unauthorized users rejected before any market data call
- Safe input limits & error formatting
"""
import pytest
from unittest.mock import MagicMock

from multi_coin.interactive import (
    Assistant,
    COMMON_NAMES,
    MarketAnalysis,
    parse_interactive_command,
)
from multi_coin.watchlist import WatchlistStore


class MockStore:
    def __init__(self, capacity=50):
        self.capacity = capacity
        self._symbols = []
        self._list_all = []
        self._due_item = None
        self._offset = 0

    def symbols(self):
        return list(self._symbols)

    def add(self, symbol):
        s = symbol.upper()
        if s not in self._symbols and len(self._symbols) >= self.capacity:
            raise ValueError(f"Watchlist capacity reached ({self.capacity} coins).")
        if s not in self._symbols:
            self._symbols.append(s)

    def remove(self, symbol):
        s = symbol.upper()
        if s in self._symbols:
            self._symbols.remove(s)
            return True
        return False

    def list_all(self):
        return [{"symbol": s, "latest_signal": "HOLD", "confidence": 0.0, "confirmation_state": "NONE", "price": 100.0} for s in self._symbols]

    def update_analysis(self, symbol, signal, confidence, price, **kwargs):
        pass

    def due(self, now=None):
        return self._due_item


def test_command_parser_natural_language():
    # Natural language variations
    cmd, coins = parse_interactive_command("Analyze BTC")
    assert cmd == "analyze" and coins == ["BTC"]

    cmd, coins = parse_interactive_command("Analyze XRP DOGE SOL")
    assert cmd == "analyze" and coins == ["XRP", "DOGE", "SOL"]

    cmd, coins = parse_interactive_command("Monitor SOL")
    assert cmd == "watch" and coins == ["SOL"]

    cmd, coins = parse_interactive_command("Stop monitoring XRP")
    assert cmd == "unwatch" and coins == ["XRP"]

    cmd, coins = parse_interactive_command("Show my watchlist")
    assert cmd == "watchlist" and coins == []

    cmd, coins = parse_interactive_command("Show latest signals")
    assert cmd == "signals" and coins == []


def test_command_parser_slash_commands():
    cmd, coins = parse_interactive_command("/analyze BTCUSDT")
    assert cmd == "analyze" and coins == ["BTCUSDT"]

    cmd, coins = parse_interactive_command("/watch ETH SOL BNB")
    assert cmd == "watch" and coins == ["ETH", "SOL", "BNB"]

    cmd, coins = parse_interactive_command("/unwatch ADA")
    assert cmd == "unwatch" and coins == ["ADA"]

    cmd, coins = parse_interactive_command("/watchlist")
    assert cmd == "watchlist" and coins == []

    cmd, coins = parse_interactive_command("/signals")
    assert cmd == "signals" and coins == []

    cmd, coins = parse_interactive_command("/status")
    assert cmd == "status" and coins == []

    cmd, coins = parse_interactive_command("/help")
    assert cmd == "help" and coins == []


def test_command_parser_input_length_and_malformed():
    # Empty
    cmd, coins = parse_interactive_command("")
    assert cmd == "" and coins == []

    # Oversized input > 300 chars
    with pytest.raises(ValueError, match="maximum allowed length"):
        parse_interactive_command("Analyze " + "A" * 350)


def test_market_analysis_common_name_resolution(monkeypatch):
    market = MarketAnalysis()
    # Mock Binance exchange info
    mock_catalog = {
        "BTCUSDT": {"symbol": "BTCUSDT", "status": "TRADING", "isSpotTradingAllowed": True},
        "ETHUSDT": {"symbol": "ETHUSDT", "status": "TRADING", "isSpotTradingAllowed": True},
        "SOLUSDT": {"symbol": "SOLUSDT", "status": "TRADING", "isSpotTradingAllowed": True},
        "DOGEUSDT": {"symbol": "DOGEUSDT", "status": "TRADING", "isSpotTradingAllowed": True},
        "XRPUSDT": {"symbol": "XRPUSDT", "status": "TRADING", "isSpotTradingAllowed": True},
    }
    market.catalog = mock_catalog
    market.expires = 9999999999.0

    # Common name resolution
    assert market.resolve("Bitcoin") == "BTCUSDT"
    assert market.resolve("ethereum") == "ETHUSDT"
    assert market.resolve("SOL") == "SOLUSDT"
    assert market.resolve("dogecoin") == "DOGEUSDT"
    assert market.resolve("Ripple") == "XRPUSDT"

    # Pair notation with slash
    assert market.resolve("BTC/USDT") == "BTCUSDT"
    assert market.resolve("eth/usdt") == "ETHUSDT"

    # Direct ticker
    assert market.resolve("SOLUSDT") == "SOLUSDT"


def test_market_analysis_ambiguous_and_invalid_symbols(monkeypatch):
    market = MarketAnalysis()
    market.catalog = {
        "BTCUSDT": {"symbol": "BTCUSDT", "status": "TRADING", "isSpotTradingAllowed": True},
    }
    market.expires = 9999999999.0

    # Ambiguous token
    with pytest.raises(ValueError, match="ambiguous"):
        market.resolve("USDT")
    with pytest.raises(ValueError, match="ambiguous"):
        market.resolve("USD")

    # Inactive or delisted
    with pytest.raises(ValueError, match="unsupported, delisted, or inactive"):
        market.resolve("LUNA")

    # Syntax invalid
    with pytest.raises(ValueError, match="not a valid Binance ticker"):
        market.resolve("$$$!!!")


def test_unauthorized_user_rejected_with_zero_calls():
    store = MockStore()
    resolve_mock = MagicMock()
    analyze_mock = MagicMock()
    sent = []

    bot = Assistant(store, owner="12345", resolve=resolve_mock, analyze=analyze_mock, send=sent.append)

    # Unauthorized from.id
    msg = {"chat": {"id": 12345, "type": "private"}, "from": {"id": 99999}, "text": "Analyze BTC"}
    bot.handle(msg)
    assert len(sent) == 0
    assert not resolve_mock.called
    assert not analyze_mock.called
    assert store.symbols() == []

    # Unauthorized chat.id
    msg2 = {"chat": {"id": 99999, "type": "private"}, "from": {"id": 12345}, "text": "Analyze BTC"}
    bot.handle(msg2)
    assert len(sent) == 0
    assert not resolve_mock.called

    # Non-private chat (e.g. group)
    msg3 = {"chat": {"id": 12345, "type": "group"}, "from": {"id": 12345}, "text": "Analyze BTC"}
    bot.handle(msg3)
    assert len(sent) == 0
    assert not resolve_mock.called


def test_authorized_multi_coin_request_and_response():
    store = MockStore()
    sent = []

    def mock_resolve(token):
        return token.upper() + "USDT"

    def mock_analyze(sym):
        return ("BUY", f"Market Price: 100.0\nConfluence Score: 75.0%\nAnalysis for {sym}")

    bot = Assistant(store, owner="42", resolve=mock_resolve, analyze=mock_analyze, send=sent.append)

    # Analyze 3 coins
    msg = {"chat": {"id": 42, "type": "private"}, "from": {"id": 42}, "text": "Analyze BTC ETH SOL"}
    bot.handle(msg)

    assert store.symbols() == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert len(sent) == 3
    assert "Analysis for BTCUSDT" in sent[0]
    assert "Analysis for ETHUSDT" in sent[1]
    assert "Analysis for SOLUSDT" in sent[2]


def test_too_many_coins_limit():
    store = MockStore()
    sent = []
    bot = Assistant(store, owner="42", resolve=lambda x: x + "USDT", analyze=lambda s: ("HOLD", s), send=sent.append)

    # 6 coins exceeds max of 5
    msg = {"chat": {"id": 42, "type": "private"}, "from": {"id": 42}, "text": "Analyze BTC ETH SOL ADA XRP DOGE"}
    bot.handle(msg)
    assert len(sent) == 1
    assert "invalid argument count" in sent[0].lower()
    assert store.symbols() == []
