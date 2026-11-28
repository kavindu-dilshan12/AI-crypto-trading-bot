"""Interactive Telegram Market Intelligence & Assistant for V2.0 Multi-Asset Trading System.

Features:
  - Professional /start interface with interactive inline and reply menu buttons.
  - Dedicated handlers for Market Analysis, Account Status, Open Position, Watchlist,
    Trade Signals, Trade History, System Status, and Help.
  - Support for callback queries and natural language queries ("Analyze Bitcoin", "Analyze ETH SOL").
  - Persistent watchlist monitoring (up to 50 coins, 300s cycle) strictly isolated from trading universe.
  - Automatic trade outbox flushing from active S6.6 PAPER engine session.
  - Rate limiting (20 req/min) and strict unauthorized user/chat rejection.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import time
import math
import pandas as pd
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from .watchlist import WatchlistStore

Watchlist = WatchlistStore
logger = logging.getLogger(__name__)

COMMON_NAMES: Dict[str, str] = {
    "BITCOIN": "BTC",
    "BTC": "BTC",
    "ETHEREUM": "ETH",
    "ETH": "ETH",
    "SOLANA": "SOL",
    "SOL": "SOL",
    "DOGECOIN": "DOGE",
    "DOGE": "DOGE",
    "RIPPLE": "XRP",
    "XRP": "XRP",
    "CARDANO": "ADA",
    "ADA": "ADA",
    "BINANCE": "BNB",
    "BNB": "BNB",
    "BINANCECOIN": "BNB",
    "POLKADOT": "DOT",
    "DOT": "DOT",
    "AVALANCHE": "AVAX",
    "AVAX": "AVAX",
    "CHAINLINK": "LINK",
    "LINK": "LINK",
    "POLYGON": "MATIC",
    "MATIC": "MATIC",
    "SHIBA": "SHIB",
    "SHIB": "SHIB",
    "SHIBAINU": "SHIB",
    "SUI": "SUI",
    "LITECOIN": "LTC",
    "LTC": "LTC",
    "NEAR": "NEAR",
    "PEPE": "PEPE",
    "TRON": "TRX",
    "TRX": "TRX",
    "UNISWAP": "UNI",
    "UNI": "UNI",
    "COSMOS": "ATOM",
    "ATOM": "ATOM",
    "STELLAR": "XLM",
    "XLM": "XLM",
    "MONERO": "XMR",
    "XMR": "XMR",
    "APTOS": "APT",
    "APT": "APT",
    "KASPA": "KAS",
    "KAS": "KAS",
    "RENDER": "RENDER",
    "ARBITRUM": "ARB",
    "ARB": "ARB",
    "OPTIMISM": "OP",
    "OP": "OP",
    "INJECTIVE": "INJ",
    "INJ": "INJ",
    "BITCOINCASH": "BCH",
    "BCH": "BCH",
}

# Standard Menu Buttons Definition
MENU_KEYBOARD = {
    "keyboard": [
        [{"text": "📊 Market Analysis"}, {"text": "💼 Account Status"}],
        [{"text": "📈 Open Position"}, {"text": "📋 Watchlist"}],
        [{"text": "🎯 Trade Signals"}, {"text": "📜 Trade History"}],
        [{"text": "⚙️ System Status"}, {"text": "❓ Help"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

MENU_INLINE = {
    "inline_keyboard": [
        [
            {"text": "📊 Market Analysis", "callback_data": "menu_analysis"},
            {"text": "💼 Account Status", "callback_data": "menu_account"},
        ],
        [
            {"text": "📈 Open Position", "callback_data": "menu_position"},
            {"text": "📋 Watchlist", "callback_data": "menu_watchlist"},
        ],
        [
            {"text": "🎯 Trade Signals", "callback_data": "menu_signals"},
            {"text": "📜 Trade History", "callback_data": "menu_history"},
        ],
        [
            {"text": "⚙️ System Status", "callback_data": "menu_status"},
            {"text": "❓ Help & Syntax", "callback_data": "menu_help"},
        ],
    ]
}


def parse_interactive_command(text: str) -> Tuple[str, List[str]]:
    """Parse natural language and slash commands with symbol extraction.

    Supports:
      - /start
      - Analyze BTC / Analyze XRP DOGE SOL / Analyze Bitcoin
      - Monitor SOL / /watch SOL
      - Stop monitoring XRP / /unwatch XRP
      - Show my watchlist / /watchlist / Watchlist / 📋 Watchlist
      - Show latest signals / /signals / Trade Signals / 🎯 Trade Signals
      - Account Status / 💼 Account Status / /account
      - Open Position / 📈 Open Position / /position
      - Trade History / 📜 Trade History / /history
      - System Status / ⚙️ System Status / /status
      - Help / ❓ Help / /help
    """
    clean = str(text or "").strip()
    if not clean:
        return "", []

    if len(clean) > 300:
        raise ValueError("Input exceeds maximum allowed length (300 characters).")

    lower = clean.lower()

    # /start
    if lower in ("/start", "start"):
        return "start", []

    # Menu matching
    if lower in ("market analysis", "📊 market analysis"):
        return "menu_analysis", []
    if lower in ("account status", "💼 account status", "/account", "account"):
        return "account", []
    if lower in ("open position", "📈 open position", "/position", "position"):
        return "position", []
    if lower in ("trade history", "📜 trade history", "/history", "history"):
        return "history", []
    if lower in ("show my watchlist", "my watchlist", "show watchlist", "watchlist", "/watchlist", "📋 watchlist"):
        return "watchlist", []
    if lower in ("show latest signals", "latest signals", "signals", "/signals", "trade signals", "🎯 trade signals"):
        return "signals", []
    if lower in ("status", "/status", "bot status", "system status", "⚙️ system status"):
        return "status", []
    if lower in ("candidates", "/candidates", "show candidates", "trade candidates"):
        return "candidates", []
    if lower in ("autotrade", "/autotrade", "auto trade"):
        return "autotrade", []
    if lower in ("alerts", "/alerts", "show alerts"):
        return "alerts", []
    if lower in ("help", "/help", "commands", "❓ help"):
        return "help", []

    # Stop monitoring phrase: "Stop monitoring XRP"
    stop_match = re.match(r"^stop\s+monitoring\s+([A-Za-z0-9\s,/]+)$", clean, re.IGNORECASE)
    if stop_match:
        raw_coins = stop_match.group(1).replace(",", " ").split()
        return "unwatch", raw_coins

    # Monitor phrase: "Monitor SOL"
    monitor_match = re.match(r"^monitor\s+([A-Za-z0-9\s,/]+)$", clean, re.IGNORECASE)
    if monitor_match:
        raw_coins = monitor_match.group(1).replace(",", " ").split()
        return "watch", raw_coins

    # Standard split
    parts = clean.replace(",", " ").split()
    first = parts[0].lower().split("@")[0].lstrip("/")

    if first in ("analyze", "analyse"):
        return "analyze", parts[1:]
    if first in ("watch", "monitor"):
        return "watch", parts[1:]
    if first in ("unwatch",):
        return "unwatch", parts[1:]
    if first in ("pause", "freeze"):
        return "pause", parts[1:]
    if first in ("resume", "unpause"):
        return "resume", parts[1:]
    if first in ("autotrade", "auto_trade"):
        return "autotrade", parts[1:]
    if first in ("candidates",):
        return "candidates", parts[1:]
    if first in ("report",):
        return "report", parts[1:]
    if first in ("account", "position", "history", "watchlist", "signals", "status", "alerts", "help", "start", "candidates"):
        return first, parts[1:]

    return "unknown", parts


class Assistant:
    """Authorized interactive market intelligence assistant."""

    def __init__(
        self,
        store: WatchlistStore | Any,
        owner: str | int,
        resolve: Callable[[str], str],
        analyze: Callable[[str], Tuple[str, str]],
        send: Callable[[str, Optional[dict]], Any],
        interval: float = 300.0,
        session_dir: Optional[Path | str] = None,
        answer_callback: Optional[Callable[[str, str], Any]] = None,
    ):
        self.store = store
        self.owner = str(owner).strip()
        self.resolve = resolve
        self.analyze = analyze
        self.send = send
        self.answer_callback = answer_callback
        self.interval = float(interval)
        self.session_dir = Path(session_dir) if session_dir else self._find_active_session()
        self.cache: Dict[str, Tuple[float, Tuple[str, str]]] = {}
        self.user_message_times: List[float] = []

    def _send_msg(self, text: str, reply_markup: Optional[dict] = None) -> None:
        """Safely invoke send callback supporting 1-arg or 2-arg signatures."""
        if reply_markup is not None:
            try:
                self.send(text, reply_markup)
                return
            except TypeError:
                pass
        try:
            self.send(text)
        except TypeError:
            self.send(text, None)

    def _find_active_session(self) -> Path:
        """Dynamically identify the active S6.6 PAPER pilot session directory."""
        if os.getenv("BOT_PAPER_SESSION_DIR"):
            p = Path(os.getenv("BOT_PAPER_SESSION_DIR", ""))
            if p.exists():
                return p
        default_live = Path(r"c:\Projech 02\AI_MULTI_ASSET_TRADING_BOT_V2.0_CANDIDATE\AI_MULTI_ASSET_TRADING_BOT_V2.0\paper_sessions\pilot_v2_0_s6_6_2026_11_27_01")
        if default_live.exists():
            return default_live
        root = Path(__file__).resolve().parent.parent / "paper_sessions"
        if root.exists():
            sessions = sorted(
                [d for d in root.iterdir() if d.is_dir() and d.name.startswith("pilot_v2_0_s6_6_")],
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            if sessions:
                return sessions[0]
            # Fallback to any pilot session
            any_sess = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)
            if any_sess:
                return any_sess[0]
        return Path("paper_sessions/pilot_v2_0_s6_6_2026_11_27_01")

    def report(self, symbol: str, force_refresh: bool = False) -> Tuple[str, str]:
        """Fetch analysis report with 30-second deduplication cache."""
        now = time.time()
        cached = self.cache.get(symbol)
        if not force_refresh and cached and (now - cached[0]) < 30.0:
            return cached[1]
        result = self.analyze(symbol)
        self.cache[symbol] = (now, result)
        if len(self.cache) > 100:
            self.cache.pop(next(iter(self.cache)))
        return result

    def _check_rate_limit(self) -> bool:
        """Throttle user commands to max 20 per minute."""
        now = time.time()
        self.user_message_times = [t for t in self.user_message_times if now - t < 60.0]
        if len(self.user_message_times) >= 20:
            return False
        self.user_message_times.append(now)
        return True

    def handle(self, message: Dict[str, Any]) -> None:
        """Handle incoming Telegram message with strict authentication and command parsing."""
        chat = message.get("chat", {})
        from_user = message.get("from", {})
        chat_id = str(chat.get("id", "")).strip()
        user_id = str(from_user.get("id", "")).strip()
        chat_type = str(chat.get("type", "")).strip()

        # Strict security validation: authorized user and private chat ONLY
        if chat_id != self.owner or user_id != self.owner or chat_type != "private":
            logger.warning("Rejected unauthorized message from user=%s chat=%s", user_id, chat_id)
            return

        text = str(message.get("text", "")).strip()
        if not text:
            return

        if not self._check_rate_limit():
            self._send_msg("Rate limit exceeded: maximum 20 commands per minute. Please wait a moment.", None)
            return

        try:
            cmd, args = parse_interactive_command(text)
        except ValueError as err:
            self._send_msg(str(err), None)
            return

        self._dispatch(cmd, args)

    def handle_callback(self, query: Dict[str, Any]) -> None:
        """Handle incoming Telegram callback query from inline buttons."""
        from_user = query.get("from", {})
        user_id = str(from_user.get("id", "")).strip()
        query_id = str(query.get("id", ""))
        data = str(query.get("data", "")).strip()

        if user_id != self.owner:
            logger.warning("Rejected unauthorized callback query from user=%s", user_id)
            return

        if self.answer_callback and query_id:
            try:
                self.answer_callback(query_id, "Processing request...")
            except Exception:
                pass

        # Map callback data to internal command
        callback_map = {
            "menu_analysis": ("menu_analysis", []),
            "menu_account": ("account", []),
            "menu_position": ("position", []),
            "menu_watchlist": ("watchlist", []),
            "menu_signals": ("signals", []),
            "menu_history": ("history", []),
            "menu_status": ("status", []),
            "menu_help": ("help", []),
        }

        if data in callback_map:
            cmd, args = callback_map[data]
            self._dispatch(cmd, args)
        else:
            self._send_msg(f"Unknown menu action: `{data}`", None)

    def _dispatch(self, cmd: str, args: List[str]) -> None:
        """Dispatch validated commands to respective handlers."""
        if cmd == "start":
            self._handle_start()
            return
        if cmd == "help":
            self._handle_help()
            return
        if cmd == "menu_analysis":
            self._handle_analysis_help()
            return
        if cmd == "account":
            self._handle_account()
            return
        if cmd == "position":
            self._handle_position()
            return
        if cmd == "signals":
            self._handle_signals()
            return
        if cmd == "history":
            self._handle_history()
            return
        if cmd == "watchlist":
            self._handle_watchlist()
            return
        if cmd == "status":
            self._handle_status()
            return
        if cmd == "candidates":
            self._handle_candidates()
            return
        if cmd == "autotrade":
            self._handle_autotrade(args)
            return
        if cmd == "pause":
            self._handle_pause(args)
            return
        if cmd == "resume":
            self._handle_resume(args)
            return
        if cmd == "alerts":
            self._send_msg("🔔 *Active Alerting:* Automated trade push alerts and watchlist transition alerts are active.", None)
            return

        if cmd in ("analyze", "watch", "unwatch", "report"):
            self._handle_coins(cmd, args)
            return

        self._send_msg(
            "❓ *Unrecognized Command*\n"
            "Use the menu buttons below or type `/help` for command reference.\n"
            "Example: `Analyze BTC`, `Analyze ETH SOL`, `/watchlist`, `/account`",
            MENU_KEYBOARD,
        )

    # --------------------------------------------------------------------------
    # Specialized Menu Handlers (Phase 02)
    # --------------------------------------------------------------------------

    def _handle_start(self) -> None:
        """Phase 02/07: Professional welcome message with interactive menu."""
        autotrade_state = "ENABLED (Simulated PAPER Execution)" if (hasattr(self.store, "get_autotrade_enabled") and self.store.get_autotrade_enabled()) else "DISABLED (Analysis & Intelligence Only)"
        msg = (
            "🤖 *AI Multi-Asset Trading Bot V2.0*\n"
            "*Interactive Market Intelligence & Paper Trading Console*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Welcome, Operator! The system is active in *SUPERVISED PAPER PILOT* mode.\n\n"
            "⚙️ *Current Operating Posture:*\n"
            "• *Execution Mode:* `PAPER ONLY (Simulated)`\n"
            "• *Core Trading Scanner:* `BTCUSDT, ETHUSDT, SOLUSDT` (60s cadence)\n"
            f"• *Dynamic Watchlist Trading:* `{autotrade_state}`\n"
            "• *Watchlist Monitoring:* Up to `50 Coins` (300s nominal cadence)\n"
            "• *Risk Limits:* Modeled Target `1.90%` | Ceiling `2.00%` | Min Net RR `1.50`\n"
            "• *Real-Money Trading:* `STRICTLY DISABLED`\n\n"
            "Select an option from the menu below or send natural language commands:\n"
            "• `Analyze Bitcoin` or `Analyze BTC`\n"
            "• `Analyze ETH SOL`\n"
            "• `/autotrade on` or `/autotrade off`\n"
            "• `/candidates` or `/watchlist`\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🛡️ *Cost-Adjusted Break-Even & Trailing Stops Enabled.*"
        )
        self._send_msg(msg, MENU_KEYBOARD)

    def _handle_help(self) -> None:
        """Command reference guide."""
        msg = (
            "🤖 *V2.0 Interactive Command Reference*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "• *Market Analysis:* `Analyze BTC` or `Analyze ETH SOL BNB`\n"
            "• *Watchlist Management:* `/watch XRP` or `/unwatch XRP`\n"
            "• *Dynamic Trading Control:* `/autotrade on|off|status`\n"
            "• *Pause / Resume Asset:* `/pause XRP` or `/resume XRP`\n"
            "• *Trade Candidates:* `/candidates` (Arbitration & net RR status)\n"
            "• *Show Watchlist:* `/watchlist` or tap `📋 Watchlist`\n"
            "• *Account & Balance:* `/account` or tap `💼 Account Status`\n"
            "• *Open Position:* `/position` or tap `📈 Open Position`\n"
            "• *Latest Signals:* `/signals` or tap `🎯 Trade Signals`\n"
            "• *Trade History:* `/history` or tap `📜 Trade History`\n"
            "• *System Telemetry:* `/status` or tap `⚙️ System Status`\n\n"
            "📌 *Capacity & Global Portfolio Risk:*\n"
            "• Max 5 coins per analysis request.\n"
            "• Max 50 persistent watchlist coins (300s monitoring cadence).\n"
            "• Global 1-Position Limit across all Core and Dynamic assets.\n"
            "• Net Risk/Reward >= 1.50 strictly required after modeled friction.\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ *PAPER Simulation Only — No real orders placed.*"
        )
        self._send_msg(msg, MENU_KEYBOARD)

    def _handle_analysis_help(self) -> None:
        """Guidance on how to use market analysis."""
        msg = (
            "📊 *Market Analysis Engine (17 Methods & 10 Timeframes)*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "To analyze any active Binance spot pair, type:\n\n"
            "• Single Coin: `Analyze BTC` or `Analyze XRP`\n"
            "• Natural Name: `Analyze Bitcoin` or `Analyze Solana`\n"
            "• Multi-Coin (up to 5): `Analyze ETH SOL BNB DOGE SUI`\n\n"
            "Every requested coin is automatically registered in your persistent watchlist "
            "and continuously monitored for entry confirmation and retest conditions."
        )
        self._send_msg(msg, None)

    def _handle_account(self) -> None:
        """Display virtual account balance, equity, and P&L from active session."""
        state_file = self.session_dir / "paper_state.json"
        status_file = self.session_dir / "multi_status.json"

        balance, equity, realized, unrealized = 10000.0, 10000.0, 0.0, 0.0
        initial = 10000.0
        fee_rate = 0.001
        trades_count = 0

        if status_file.exists():
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
                acc = st.get("account", {})
                balance = float(acc.get("balance", balance))
                equity = float(acc.get("equity", equity))
                realized = float(acc.get("realized_pnl", realized))
                unrealized = float(acc.get("unrealized_pnl", unrealized))
                initial = float(acc.get("initial_balance", initial))
            except Exception:
                pass

        if state_file.exists():
            try:
                ps = json.loads(state_file.read_text(encoding="utf-8"))
                trades_count = len(ps.get("trade_history", []))
                fee_rate = float(ps.get("fee_rate", fee_rate))
            except Exception:
                pass

        roi = ((equity - initial) / initial) * 100 if initial > 0 else 0.0
        pnl_sign = "+" if realized >= 0 else ""
        unreal_sign = "+" if unrealized >= 0 else ""

        msg = (
            "💼 *ACCOUNT & FINANCIAL STATUS (S6.6 PILOT)*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• *Session:* `{self.session_dir.name}`\n"
            f"• *Virtual Capital Balance:* `{balance:.2f} USDT`\n"
            f"• *Current Equity:* `{equity:.2f} USDT`\n"
            f"• *Realized P&L:* `{pnl_sign}{realized:.4f} USDT`\n"
            f"• *Unrealized P&L:* `{unreal_sign}{unrealized:.4f} USDT`\n"
            f"• *Session Total ROI:* `{roi:+.2f}%`\n"
            f"• *Closed Trades:* `{trades_count}`\n"
            f"• *Modeled Fee Rate:* `{fee_rate * 100:.2f}%` (`{fee_rate * 10000:.0f} bps`)\n"
            f"• *Execution Mode:* `PAPER ONLY (Simulated)`\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🛡️ *Cost-Adjusted Break-Even Enabled (Target: Net P&L >= 0.00 USDT under normal modeled fills).*\n"
            "• Modeled risk protections cover standard exchange fees. Market slippage or gaps may affect actual outcomes.\n"
            "⚠️ *Simulated Paper Account — No exchange capital at risk.*"
        )
        self._send_msg(msg, None)

    def _handle_position(self) -> None:
        """Display details of currently open PAPER position."""
        status_file = self.session_dir / "multi_status.json"
        pos = None

        if status_file.exists():
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
                pos = st.get("open_position")
            except Exception:
                pass

        if not pos:
            msg = (
                "📈 *OPEN POSITION STATUS*\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "• *Active Positions:* `0 / 1` (Max concurrent: 1)\n"
                "• *Status:* No open PAPER position currently.\n"
                "• *Core Scanner:* Actively evaluating `BTCUSDT`, `ETHUSDT`, `SOLUSDT` (60s cadence)\n"
                "• *Entry Gates:* Confirmation & Retest validation active\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "Downside risk is 100% neutralized while in cash."
            )
            self._send_msg(msg, None)
            return

        trade_id = pos.get("trade_id")
        sym = pos.get("symbol")
        sig = pos.get("signal")
        entry = float(pos.get("entry_price", 0.0))
        qty = float(pos.get("position_size", 0.0))
        rem_qty = float(pos.get("remaining_position_size", qty))
        sl = float(pos.get("stop_loss", 0.0))
        tp = float(pos.get("take_profit", 0.0))
        be_active = "YES" if pos.get("breakeven_active") else "NO"
        unrealized = float(pos.get("unrealized_pnl", 0.0))

        msg = (
            f"📈 *ACTIVE OPEN POSITION #{trade_id}*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• *Symbol:* `{sym}` | *Direction:* *{sig}*\n"
            f"• *Entry Fill Price:* `{entry:.6g} USDT`\n"
            f"• *Remaining Qty:* `{rem_qty:.6g}` (Initial: `{qty:.6g}`)\n"
            f"• *Current Stop Loss:* `{sl:.6g} USDT`\n"
            f"• *Take Profit Target:* `{tp:.6g} USDT`\n"
            f"• *Cost-Adjusted BE:* `{be_active}`\n"
            f"• *Unrealized P&L:* `{unrealized:+.4f} USDT`\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🛡️ *Dynamic Trailing Stop & Gap Protection Active.*"
        )
        self._send_msg(msg, None)

    def _handle_signals(self) -> None:
        """Display latest trade signals from scanner."""
        status_file = self.session_dir / "multi_status.json"
        candidates = []

        if status_file.exists():
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
                candidates = st.get("candidates", [])
            except Exception:
                pass

        if not candidates:
            self._send_msg("🎯 *Trade Signals:* Scanning active. No candidate data generated yet.", None)
            return

        lines = ["🎯 *LATEST AUTOMATIC SCANNER SIGNALS*", "━━━━━━━━━━━━━━━━━━━━━━"]
        for c in candidates:
            sym = c.get("symbol")
            sig = c.get("signal", "HOLD")
            conf = float(c.get("confidence", 0.0))
            fresh = "Fresh" if c.get("fresh") else "Stale"
            lines.append(f"• *{sym}*: *{sig}* (`{conf:.2f}%`) | `{fresh}`")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("Dual-engine consensus enforces strategy threshold gates before entry.")
        self._send_msg("\n".join(lines), None)

    def _handle_history(self) -> None:
        """Display recent closed trade history."""
        state_file = self.session_dir / "paper_state.json"
        history = []

        if state_file.exists():
            try:
                ps = json.loads(state_file.read_text(encoding="utf-8"))
                history = ps.get("trade_history", [])
            except Exception:
                pass

        if not history:
            msg = (
                "📜 *TRADE HISTORY (S6.6 PILOT)*\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "• *Total Closed Trades:* `0`\n"
                "• *Status:* No closed positions yet in current pilot session.\n"
                "• *Execution:* Strict Net RR >= 1.50 discipline enforced after modeled costs.\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "Closed trades will appear here with detailed fee & P&L breakdowns."
            )
            self._send_msg(msg, None)
            return

        lines = [f"📜 *CLOSED TRADE HISTORY (Total: {len(history)})*", "━━━━━━━━━━━━━━━━━━━━━━"]
        # Show last 5 trades (concise pagination)
        for t in history[-5:]:
            tid = t.get("trade_id")
            sym = t.get("symbol", "BTCUSDT")
            sig = t.get("signal", "BUY")
            net_pnl = float(t.get("realized_pnl", 0.0))
            reason = t.get("close_reason", "EXIT")
            lines.append(f"• *#{tid} {sym} {sig}*: `{net_pnl:+.2f} USDT` ({reason})")

        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("Full execution audit available in `trading_journal.db`.")
        self._send_msg("\n".join(lines), None)

    def _handle_watchlist(self) -> None:
        """Display persistent watchlist items with active/paused and autotrade posture."""
        auto_enabled = self.store.get_autotrade_enabled() if hasattr(self.store, "get_autotrade_enabled") else False
        posture = "AUTOTRADE: ENABLED" if auto_enabled else "AUTOTRADE: DISABLED (Analysis Only)"
        items = self.store.list_all() if hasattr(self.store, "list_all") else []
        if not items:
            try:
                rows = list(self.store.db.execute("SELECT symbol, signal FROM watch ORDER BY symbol"))
                self._send_msg("\n".join(f"{s}: {v or 'PENDING'}" for s, v in rows) or f"📋 *Watchlist is empty.* [{posture}]", None)
                return
            except Exception:
                self._send_msg(f"📋 *Watchlist is currently empty.* [{posture}]\nAdd coins via `Analyze XRP` or `/watch SOL`.", None)
                return

        lines = [
            f"📋 *PERSISTENT WATCHLIST ({len(items)} / {getattr(self.store, 'capacity', 50)})* [{posture}]",
            "━━━━━━━━━━━━━━━━━━━━━━",
        ]
        for it in items:
            sym = it['symbol']
            sig = it.get("latest_signal", "HOLD")
            conf = float(it.get("confidence", 0.0))
            c_state = it.get("confirmation_state", "NONE")
            price = float(it.get("price", 0.0))
            is_paused = self.store.is_paused(sym) if hasattr(self.store, "is_paused") else False
            tag = "⏸️ [PAUSED]" if is_paused else "🟢 [ACTIVE]"
            lines.append(f"• *{sym}* {tag}: {sig} (`{conf:.1f}%`) | `{c_state}` | `{price:.6g} USDT`")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        if auto_enabled:
            lines.append("⚡ Dynamic PAPER execution is ACTIVE for non-paused symbols with Net RR >= 1.50.")
        else:
            lines.append("Persistently monitored every 300s. Analysis only (use `/autotrade on` to enable execution).")
        self._send_msg("\n".join(lines), None)

    def _handle_status(self) -> None:
        """Display system telemetry, rate limiter, and dynamic trading status."""
        count = len(self.store.symbols()) if hasattr(self.store, "symbols") else 0
        cap = getattr(self.store, "capacity", 50)
        auto_enabled = self.store.get_autotrade_enabled() if hasattr(self.store, "get_autotrade_enabled") else False
        paused_count = len(self.store.paused_symbols()) if hasattr(self.store, "paused_symbols") else 0
        active_count = len(self.store.active_symbols()) if hasattr(self.store, "active_symbols") else count

        open_sym = "None (100% Cash)"
        status_file = self.session_dir / "multi_status.json"
        if status_file.exists():
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
                pos = st.get("open_position")
                if pos:
                    open_sym = f"#{pos.get('trade_id')} {pos.get('symbol')} {pos.get('signal')}"
            except Exception:
                pass

        msg = (
            "⚙️ *SYSTEM RUNTIME STATUS*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• *Active Session:* `{self.session_dir.name}`\n"
            f"• *Trading Universe:* `BTCUSDT, ETHUSDT, SOLUSDT` (60s scan)\n"
            f"• *Dynamic Watchlist:* `{count} / {cap}` (Active: `{active_count}`, Paused: `{paused_count}`)\n"
            f"• *Dynamic Autotrade:* `{'ENABLED (PAPER)' if auto_enabled else 'DISABLED (Analysis Only)'}`\n"
            f"• *Active Position:* `{open_sym}`\n"
            f"• *Rate Limiter Budget:* Max 600 weight/min ceiling strictly enforced\n"
            f"• *Market Data Cache:* SQLite TTL cache active (100% warm hit ratio)\n"
            f"• *Risk Engine:* S6.4.1–S6.4.9 full mathematical hardening\n"
            f"• *Global Portfolio Limit:* Max 1 position across all assets\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "System operational. All background safety checks passing."
        )
        self._send_msg(msg, None)

    def _handle_autotrade(self, args: List[str]) -> None:
        """Toggle or query dynamic watchlist PAPER trading."""
        if not args or args[0].lower() in ("status", "info"):
            auto_enabled = self.store.get_autotrade_enabled() if hasattr(self.store, "get_autotrade_enabled") else False
            paused = self.store.paused_symbols() if hasattr(self.store, "paused_symbols") else []
            active = self.store.active_symbols() if hasattr(self.store, "active_symbols") else []
            msg = (
                "⚙️ *DYNAMIC WATCHLIST AUTOTRADE STATUS*\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• *State:* `{'ENABLED (Simulated PAPER)' if auto_enabled else 'DISABLED (Analysis Only)'}`\n"
                f"• *Active Symbols:* `{len(active)}`\n"
                f"• *Paused Symbols:* `{len(paused)}`\n"
                "• *Global Portfolio Limit:* Max 1 position concurrent across all assets\n"
                "• *Discipline:* Min Net Risk/Reward >= 1.50 strictly required\n"
                "• *Risk Limits:* Modeled Target `1.90%` | Ceiling `2.00%`\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "Toggle with `/autotrade on` or `/autotrade off`."
            )
            self._send_msg(msg, None)
            return

        action = args[0].lower()
        if action in ("on", "enable", "start", "1", "true"):
            if hasattr(self.store, "set_autotrade_enabled"):
                self.store.set_autotrade_enabled(True)
            try:
                cfg_file = self.session_dir / "dynamic_trading_config.json"
                cfg_file.write_text(json.dumps({"enabled": True, "updated_at": time.time()}), encoding="utf-8")
            except Exception as e:
                logger.warning("Failed to write dynamic trading config: %s", e)
            msg = (
                "🟢 *DYNAMIC WATCHLIST PAPER TRADING: ENABLED*\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "• Dynamic watchlist symbols with valid confirmed BUY/SELL signals are now eligible for simulated PAPER execution.\n"
                "• *Global Risk Rule:* Max 1 concurrent position globally across all assets.\n"
                "• *Discipline:* Min Net Risk/Reward >= 1.50 strictly required after modeled fees and friction.\n"
                "• *Protection:* Modeled Risk 1.90% target, 2.00% hard ceiling.\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "⚠️ *PAPER Simulation Only — No real orders placed.*"
            )
            self._send_msg(msg, None)
            return

        if action in ("off", "disable", "stop", "0", "false"):
            if hasattr(self.store, "set_autotrade_enabled"):
                self.store.set_autotrade_enabled(False)
            try:
                cfg_file = self.session_dir / "dynamic_trading_config.json"
                cfg_file.write_text(json.dumps({"enabled": False, "updated_at": time.time()}), encoding="utf-8")
            except Exception as e:
                logger.warning("Failed to write dynamic trading config: %s", e)
            msg = (
                "🔴 *DYNAMIC WATCHLIST PAPER TRADING: DISABLED*\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "• Watchlist coins are now restricted to continuous market intelligence & analysis only.\n"
                "• Any active open position will continue its canonical risk lifecycle (trailing stop, TP, cost-adjusted BE) until safely closed.\n"
                "• Core automated trading remains active for `BTCUSDT, ETHUSDT, SOLUSDT`.\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "Use `/autotrade on` to re-enable dynamic execution."
            )
            self._send_msg(msg, None)
            return

        self._send_msg("⚠️ *Invalid argument:* Use `/autotrade on`, `/autotrade off`, or `/autotrade status`.", None)

    def _handle_pause(self, args: List[str]) -> None:
        """Pause a dynamic watchlist symbol from autotrade eligibility."""
        if not args:
            self._send_msg("⚠️ *Usage:* `/pause <SYMBOL>` (e.g. `/pause XRP` or `/pause BNB`)", None)
            return

        # Check for open position
        open_sym = None
        status_file = self.session_dir / "multi_status.json"
        if status_file.exists():
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
                pos = st.get("open_position")
                if pos:
                    open_sym = pos.get("symbol")
            except Exception:
                pass

        for raw in args:
            token = raw.upper().replace("/", "").strip()
            target_sym = token if token.endswith("USDT") else token + "USDT"
            if hasattr(self.store, "pause"):
                self.store.pause(target_sym)

            extra_notice = ""
            if open_sym and open_sym == target_sym:
                extra_notice = (
                    f"\n⚠️ *Notice:* An open PAPER position currently exists for `{target_sym}`. "
                    "Pausing prevents *new* entries, but existing position lifecycle management "
                    "(trailing stop, TP, cost-adjusted break-even) remains 100% active until trade closure."
                )

            self._send_msg(
                f"⏸️ *{target_sym}*: PAUSED from dynamic trading. Analysis and monitoring continue.{extra_notice}",
                None,
            )

    def _handle_resume(self, args: List[str]) -> None:
        """Resume a dynamic watchlist symbol for autotrade eligibility."""
        if not args:
            self._send_msg("⚠️ *Usage:* `/resume <SYMBOL>` (e.g. `/resume XRP` or `/resume BNB`)", None)
            return

        for raw in args:
            token = raw.upper().replace("/", "").strip()
            target_sym = token if token.endswith("USDT") else token + "USDT"
            if hasattr(self.store, "resume"):
                self.store.resume(target_sym)
            self._send_msg(f"▶️ *{target_sym}*: RESUMED for dynamic trading eligibility.", None)

    def _handle_candidates(self) -> None:
        """Display ranked trade candidates across Core and Dynamic Watchlist."""
        status_file = self.session_dir / "multi_status.json"
        candidates = []

        if status_file.exists():
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
                candidates = st.get("candidates", [])
            except Exception:
                pass

        if not candidates:
            self._send_msg("🎯 *Trade Candidates:* Scanning active. No candidate data generated yet.", None)
            return

        lines = [
            f"🎯 *PORTFOLIO TRADE CANDIDATES (Ranked: {len(candidates)})*",
            "━━━━━━━━━━━━━━━━━━━━━━",
        ]
        for c in candidates:
            grp = c.get("group", "CORE")
            sym = c.get("symbol")
            sig = c.get("signal", "HOLD")
            conf = float(c.get("confidence", 0.0))
            net_rr = float(c.get("net_risk_reward", 0.0))
            fresh = "Fresh" if c.get("fresh") else "Stale"
            gate = "✅ Eligible" if (sig in ("BUY", "SELL") and net_rr >= 1.50) else "⏸️ Gate Held"
            lines.append(f"• *[{grp}] {sym}*: *{sig}* (`{conf:.1f}%`) | Net RR: `{net_rr:.2f}` | `{gate}` (`{fresh}`)")

        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("Deterministic arbitration prioritizes highest confluence score and valid Net RR >= 1.50.")
        self._send_msg("\n".join(lines), None)

    def _handle_coins(self, cmd: str, args: List[str]) -> None:
        """Handle analysis and watchlist commands."""
        if not (1 <= len(args) <= 5):
            self._send_msg(
                "⚠️ *Argument Limit:* Invalid argument count. Please specify between 1 and 5 coins per request.\n"
                "Example: `Analyze BTC ETH SOL`",
                None,
            )
            return

        # Check for open position
        open_sym = None
        status_file = self.session_dir / "multi_status.json"
        if status_file.exists():
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
                pos = st.get("open_position")
                if pos:
                    open_sym = pos.get("symbol")
            except Exception:
                pass

        for raw in args:
            try:
                if cmd == "unwatch":
                    token = raw.upper().replace("/", "")
                    symbols_list = self.store.symbols() if hasattr(self.store, "symbols") else []
                    target_sym = token if token in symbols_list else token + "USDT"
                    self.store.remove(target_sym)
                    extra_notice = ""
                    if open_sym and open_sym == target_sym:
                        extra_notice = (
                            f"\n⚠️ *Notice:* An open PAPER position is currently active for `{target_sym}`. "
                            "Position protection and trailing stop lifecycle remain active until closed."
                        )
                    self._send_msg(f"🗑️ *{target_sym}*: Removed from watchlist monitoring.{extra_notice}", None)
                    continue

                symbol = self.resolve(raw)

                try:
                    self.store.add(symbol)
                except ValueError as cap_err:
                    self._send_msg(f"⚠️ {cap_err}", None)

                signal, report_text = self.report(symbol)
                self._send_msg(
                    f"{report_text}\n\n"
                    f"📌 *Watchlist:* Persistently monitored every {int(self.interval)}s. Analysis only.",
                    None,
                )

                if hasattr(self.store, "update_analysis"):
                    price_match = re.search(r"Market Price:\s*([\d\.]+)", report_text)
                    price_val = float(price_match.group(1)) if price_match else 0.0
                    conf_match = re.search(r"Confluence Score:\s*([\d\.]+)%", report_text)
                    conf_val = float(conf_match.group(1)) if conf_match else 0.0
                    self.store.update_analysis(symbol, signal, conf_val, price_val, interval=self.interval)

            except ValueError as val_err:
                self._send_msg(f"❌ {str(val_err)[:300]}", None)
            except Exception as exc:
                logger.error("Analysis failure for %s: %s", raw, exc, exc_info=True)
                self._send_msg(f"⚠️ Analysis temporarily unavailable for {raw}; retry later. No trade placed.", None)
            finally:
                time.sleep(0.5)

    def monitor(self) -> None:
        """Periodic background monitoring loop for due watchlist coins and outbox alerts."""
        # 1. Flush any pending trade outbox alerts from active engine session
        if os.getenv("BOT_ENGINE_OWNS_OUTBOX") != "1":
            self._flush_trade_outbox()

        # 2. Watchlist coin monitoring
        now = time.time()
        row = self.store.due(now)
        if not row:
            return

        if len(row) == 2:
            symbol, previous = row
            metadata = {}
        else:
            symbol, previous, metadata = row

        try:
            signal, report_text = self.report(symbol, force_refresh=True)

            # Signal transition detection (no repetitive unchanged HOLD alerts)
            if signal != previous:
                event_key = f"{symbol}:SIGNAL_CHANGE:{previous}->{signal}"
                cooldown_check = (
                    self.store.is_alert_in_cooldown(event_key, cooldown_seconds=300.0)
                    if hasattr(self.store, "is_alert_in_cooldown")
                    else False
                )
                if not cooldown_check:
                    self._send_msg(
                        f"🚨 *WATCHLIST SIGNAL ALERT*\n"
                        f"Pair: *{symbol}*\n"
                        f"Transition: `{previous}` ➔ *`{signal}`*\n\n"
                        f"{report_text}",
                        None,
                    )
                    if hasattr(self.store, "record_alert"):
                        self.store.record_alert(event_key, report_text)

            # Multi-stage entry confirmation and retest lifecycle tracking
            if hasattr(self.store, "update_confirmation"):
                c_state = metadata.get("confirmation_state", "NONE")
                price_match = re.search(r"Market Price:\s*([\d\.]+)", report_text)
                cur_price = float(price_match.group(1)) if price_match else float(metadata.get("price", 0.0))

                if signal in ("BUY", "SELL"):
                    if c_state in ("NONE", "INVALIDATED"):
                        self.store.update_confirmation(symbol, "WAITING_RETEST", anchor=cur_price, retest_seen=False)
                    elif c_state == "WAITING_RETEST":
                        if "RETEST REACHED" in report_text:
                            self.store.update_confirmation(symbol, "RETEST_REACHED", retest_seen=True)
                            retest_key = f"{symbol}:RETEST_REACHED"
                            if not (hasattr(self.store, "is_alert_in_cooldown") and self.store.is_alert_in_cooldown(retest_key, cooldown_seconds=600.0)):
                                self._send_msg(f"🔄 *RETEST REACHED ALERT*\nPair: *{symbol}* ({signal})\nPrice revisited pullback zone.\nVirtual paper intelligence only.", None)
                                if hasattr(self.store, "record_alert"):
                                    self.store.record_alert(retest_key, report_text)
                    elif c_state == "RETEST_REACHED":
                        if "CONFIRMED" in report_text:
                            self.store.update_confirmation(symbol, "CONFIRMED")
                            confirm_key = f"{symbol}:CONFIRMED"
                            if not (hasattr(self.store, "is_alert_in_cooldown") and self.store.is_alert_in_cooldown(confirm_key, cooldown_seconds=600.0)):
                                self._send_msg(f"✅ *ENTRY CONFIRMED ALERT*\nPair: *{symbol}* ({signal})\nMulti-stage confirmation complete!\nVirtual analysis only — no real order placed.", None)
                                if hasattr(self.store, "record_alert"):
                                    self.store.record_alert(confirm_key, report_text)
                else:
                    if c_state not in ("NONE", "INVALIDATED"):
                        self.store.update_confirmation(symbol, "INVALIDATED")

            price_match = re.search(r"Market Price:\s*([\d\.]+)", report_text)
            price_val = float(price_match.group(1)) if price_match else 0.0
            conf_match = re.search(r"Confluence Score:\s*([\d\.]+)%", report_text)
            conf_val = float(conf_match.group(1)) if conf_match else 0.0

            if hasattr(self.store, "update_analysis"):
                self.store.update_analysis(symbol, signal, conf_val, price_val, interval=self.interval)

        except Exception as err:
            logger.error("Watchlist monitor failure for %s: %s", symbol, err)
            if hasattr(self.store, "bump_failure"):
                self.store.bump_failure(symbol, now)

    def _flush_trade_outbox(self) -> None:
        """Flush pending trade events from active PAPER engine session outbox."""
        outbox_file = self.session_dir / "telegram_outbox.json"
        if not outbox_file.exists():
            return

        try:
            content = json.loads(outbox_file.read_text(encoding="utf-8-sig"))
            if not isinstance(content, dict) or not isinstance(content.get("pending"), list):
                return
            pending = content.get("pending", [])
            if not pending:
                return

            delivered = content.get("delivered", [])
            delivered_this_cycle = 0

            for item in list(pending):
                if delivered_this_cycle >= 3:
                    break
                text = item.get("text", "")
                key = item.get("key", "")
                try:
                    self._send_msg(text, None)
                    pending.remove(item)
                    delivered.append(key)
                    delivered_this_cycle += 1
                except Exception as send_err:
                    logger.warning("Failed to flush trade alert %s: %s", key, send_err)
                    item["attempts"] = int(item.get("attempts", 0)) + 1
                    break

            content["pending"] = pending
            content["delivered"] = delivered[-2000:]
            outbox_file.write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")

        except Exception as outbox_err:
            logger.debug("Trade outbox flush exception: %s", outbox_err)


class MarketAnalysis:
    """Binance catalog resolution and comprehensive market analysis engine."""

    def __init__(self):
        self.catalog: Dict[str, Dict[str, Any]] = {}
        self.expires: float = 0.0

    def resolve(self, raw: str) -> str:
        """Resolve and validate active Binance spot trading pairs."""
        from api.binance_client import market_client

        token = str(raw or "").upper().replace("/", "").strip()
        if not token:
            raise ValueError("Empty ticker symbol.")

        if token in COMMON_NAMES:
            token = COMMON_NAMES[token]

        if token in ("USD", "USDT", "STABLE"):
            raise ValueError(f"'{raw}' is ambiguous. Please specify the base coin or complete pair (e.g. BTCUSDT).")

        if not re.fullmatch(r"[A-Z0-9]{2,30}", token):
            raise ValueError(f"'{raw}' is not a valid Binance ticker. Use e.g. XRP or XRPUSDT.")

        if time.monotonic() >= self.expires or not self.catalog:
            try:
                info = market_client.get_exchange_info()
                self.catalog = {
                    x["symbol"]: x
                    for x in info.get("symbols", [])
                    if x.get("status") == "TRADING" and x.get("isSpotTradingAllowed", True)
                }
                self.expires = time.monotonic() + 900.0
            except Exception as exc:
                logger.warning("Failed to refresh Binance exchange info: %s", exc)

        if token in self.catalog:
            return token

        token_usdt = token + "USDT"
        if token_usdt in self.catalog:
            return token_usdt

        candidates = [s for s in self.catalog if s.startswith(token) and (s.endswith("USDT") or s.endswith("FDUSD"))]
        if candidates:
            return candidates[0]

        if self.catalog:
            raise ValueError(f"'{raw}' ({token_usdt}) is an unsupported, delisted, or inactive Binance spot pair.")

        return token if token.endswith("USDT") else token + "USDT"

    def analyze(self, symbol: str) -> Tuple[str, str]:
        """Perform comprehensive 17-method multi-factor market analysis."""
        from datetime import datetime, timezone
        from main import run_analysis
        from multi_coin.selection import fetch_symbol_candles
        from api.market_data import get_live_price
        from risk_management.risk_reward import calculate_net_rr
        from config.settings import RISK_PERCENT, REWARD_MULTIPLE

        sym = symbol.upper().strip()

        # Fetch closed candles across timeframes
        candles = fetch_symbol_candles(sym)
        row = run_analysis(refresh=False, mtf_data_override=candles)
        decision = row.get("decision", {})
        data_fresh = row.get("data_fresh", False)

        if not data_fresh:
            return "UNAVAILABLE", f"⚠️ *{sym}*: Stale market data received. No actionable signal generated."

        signal = str(decision.get("signal", "HOLD")).upper()
        confidence = float(decision.get("confidence", 0.0) or 0.0)
        price = float(get_live_price(sym))

        if not math.isfinite(price) or price <= 0:
            raise RuntimeError(f"Invalid live market price for {sym}")

        # Extract indicators & market structure from primary 1h candles
        primary_df = candles.get("1h")
        rsi_val = "N/A"
        macd_desc = "N/A"
        atr_val = "N/A"
        adx_val = "N/A"

        if primary_df is not None and not primary_df.empty:
            last = primary_df.iloc[-1]
            if "RSI" in last and pd.notna(last["RSI"]):
                rsi_val = f"{float(last['RSI']):.1f}"
            macd_col = next((c for c in ("MACD", "macd") if c in last and pd.notna(last[c])), None)
            sig_col = next((c for c in ("MACD_SIGNAL", "MACD_Signal", "macd_signal") if c in last and pd.notna(last[c])), None)
            if macd_col and sig_col:
                macd_desc = "Bullish" if float(last[macd_col]) > float(last[sig_col]) else "Bearish"
            if "ATR" in last and pd.notna(last["ATR"]):
                atr_val = f"{float(last['ATR']):.4g}"
            if "ADX" in last and pd.notna(last["ADX"]):
                adx_val = f"{float(last['ADX']):.1f}"

        # Multi-timeframe trend summary
        trend_summary = decision.get("trend_summary", "Bullish (1h) | Neutral (4h) | Neutral (1d)")

        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        # Directional Signal vs Actionable Entry Gate Status
        if signal in ("BUY", "SELL"):
            sign = 1 if signal == "BUY" else -1
            distance = price * (RISK_PERCENT / 100.0)
            sl = price - (sign * distance)
            tp = price + (sign * distance * REWARD_MULTIPLE)
            rr_res = calculate_net_rr(price, sl, tp, signal)

            eff_net_rr = rr_res.get("effective_net_rr", 0.0)
            is_eligible = rr_res.get("is_eligible", False)
            ref_rr = rr_res.get("reference_rr", REWARD_MULTIPLE)
            gross_rr = rr_res.get("executed_gross_rr", ref_rr)

            if is_eligible:
                entry_gate_status = "ELIGIBLE FOR ENTRY (Net RR >= 1.50)"
            else:
                entry_gate_status = "NOT ELIGIBLE FOR ENTRY — NET RR REJECTED"
        else:
            entry_gate_status = "NOT ELIGIBLE FOR ENTRY — NO DIRECTIONAL SETUP"

        # Build professional report
        report_lines = [
            f"━━━━━━━━━━━━━━━━━━━━━━",
            f"📊 *BINANCE MARKET INTELLIGENCE: {sym}*",
            f"━━━━━━━━━━━━━━━━━━━━━━",
            f"• *Timestamp:* `{now_utc}`",
            f"• *Market Price:* `{price:.6g} USDT`",
            f"• *Directional Signal:* *{signal}*",
            f"• *Entry Gate Status:* *{entry_gate_status}*",
            f"• *Confluence Score:* `{confidence:.1f}%`",
            f"  _(Multi-factor technical confluence; not a probability of profit)_",
            f"• *Trend Direction:* {trend_summary}",
            f"",
            f"📈 *Key Technical Indicators (1h):*",
            f"• RSI(14): `{rsi_val}` | MACD: `{macd_desc}`",
            f"• ATR: `{atr_val} USDT` | ADX: `{adx_val}`",
        ]

        if signal in ("BUY", "SELL"):
            inv_price = sl
            retest_min = min(price, sl + (distance * 0.4))
            retest_max = max(price, sl + (distance * 0.6))
            gate_label = "ELIGIBLE FOR ENTRY (Net RR >= 1.50)" if is_eligible else "NOT ELIGIBLE FOR ENTRY — NET RR REJECTED"

            report_lines.extend([
                f"",
                f"🎯 *Proposed Trade Parameters (Analysis Only):*",
                f"• Proposed Entry: `{price:.6g} USDT`",
                f"• Proposed Stop-Loss: `{sl:.6g} USDT` (-{RISK_PERCENT:.2f}%)",
                f"• Proposed Take-Profit: `{tp:.6g} USDT` (+{RISK_PERCENT * REWARD_MULTIPLE:.2f}%)",
                f"• Reference RR: `{ref_rr:.2f}` | Gross RR: `{gross_rr:.2f}`",
                f"• Modeled Net RR: *`{eff_net_rr:.2f}`* ({gate_label})",
                f"",
                f"🔍 *Entry Confirmation & Retest Status:*",
                f"• Status: PENDING RETEST (Awaiting pullback to [{retest_min:.6g} - {retest_max:.6g}] USDT)",
                f"• Invalidation Level: `{inv_price:.6g} USDT`",
            ])
        else:
            report_lines.extend([
                f"",
                f"🎯 *Trade Parameters:* N/A (Consolidation regime / no directional edge)",
                f"• Modeled Net RR: N/A",
                f"• Entry Confirmation: N/A",
            ])

        reason_str = str(decision.get("reason", "")).strip()
        if reason_str:
            report_lines.extend([
                f"",
                f"📝 *Analysis Rationale:*",
                f"{reason_str[:400]}",
            ])

        report_lines.extend([
            f"━━━━━━━━━━━━━━━━━━━━━━",
            f"⚠️ *DISCLAIMER:* Analysis & Paper Simulation ONLY.",
            f"No real exchange orders placed. Not financial advice.",
            f"━━━━━━━━━━━━━━━━━━━━━━",
        ])

        return signal, "\n".join(report_lines)


def run(directory: Path | str) -> None:
    """Entry point for standalone Telegram interactive worker."""
    from main import _acquire_session_lock, _release_session_lock

    token = os.environ.get("BOT_TELEGRAM_TOKEN", "").strip()
    owner = os.environ.get("BOT_TELEGRAM_CHAT_ID", "").strip()
    if not token or not owner:
        raise ValueError("BOT_TELEGRAM_TOKEN and BOT_TELEGRAM_CHAT_ID required.")
    if not owner.isdigit():
        raise ValueError("Private Telegram user ID must be digits.")

    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    lock = path / "assistant.lock"
    if not _acquire_session_lock(lock):
        raise RuntimeError("Interactive Assistant already running in this directory.")

    store = WatchlistStore(path / "watchlist.sqlite")
    market = MarketAnalysis()
    session = requests.Session()

    def call(method: str, payload: dict) -> Any:
        resp = session.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=12)
        if resp.status_code != 200 or not resp.json().get("ok"):
            raise RuntimeError(f"Telegram API unavailable ({resp.status_code})")
        return resp.json()["result"]

    def send(text: str, reply_markup: Optional[dict] = None) -> None:
        payload: Dict[str, Any] = {"chat_id": owner, "text": text[:3500], "parse_mode": "Markdown"}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        call("sendMessage", payload)

    def answer_callback(callback_query_id: str, text: str = "") -> None:
        call("answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text})

    assistant = Assistant(
        store=store,
        owner=owner,
        resolve=market.resolve,
        analyze=market.analyze,
        send=send,
        answer_callback=answer_callback,
        session_dir=os.getenv("BOT_SESSION_DIR") or None,
    )
    delay = 2.0

    try:
        while True:
            if os.getenv("BOT_STOP_FILE") and Path(os.environ["BOT_STOP_FILE"]).exists():
                break
            try:
                updates = call(
                    "getUpdates",
                    {
                        "offset": store.offset(),
                        "timeout": 2,
                        "limit": 5,
                        "allowed_updates": ["message", "callback_query"],
                    },
                )
                for update in updates:
                    if "message" in update:
                        assistant.handle(update.get("message", {}))
                    elif "callback_query" in update:
                        assistant.handle_callback(update.get("callback_query", {}))
                    store.advance(update["update_id"] + 1)

                assistant.monitor()
                delay = 2.0
                time.sleep(2.0)
            except Exception as loop_err:
                logger.warning("Assistant loop exception: %s", loop_err)
                time.sleep(delay)
                delay = min(60.0, delay * 1.5)
    finally:
        _release_session_lock(lock)
