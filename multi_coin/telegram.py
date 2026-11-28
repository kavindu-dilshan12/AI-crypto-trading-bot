"""Telegram event delivery with durable retry queue; NEVER sends exchange orders.

All outbox files contain alert text and identifiers only, not credentials. Delivery
is at-least-once: a crash after Telegram accepts but before local acknowledgement
can cause a duplicate. Event IDs are persisted to minimize repeat alerts.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

import requests


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class TelegramOutbox:
    """Append-first durable outbox. Secrets are never saved or printed."""

    def __init__(self, path: Path, *, token: str = "", chat_id: str = "", enabled: bool = True,
                 sender=None):
        self.path = Path(path)
        self.enabled = bool(enabled)
        self._token = token.strip()
        self._chat_id = chat_id.strip()
        self._sender = sender or requests.post
        self.state: Dict[str, Any] = {"version": 1, "delivered": [], "pending": []}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("pending"), list):
                    self.state = loaded
            except Exception:
                pass

    def queue(self, key: str, message: str) -> bool:
        """Durable enqueue. Always saves locally so alerts are never lost."""
        key = str(key)
        if not key:
            return False
        # Deduplication check against pending and delivered
        if any(p.get("key") == key for p in self.state["pending"]) or key in self.state["delivered"]:
            return False
        if len(self.state["pending"]) >= 500:
            raise RuntimeError("Telegram outbox full; no alert silently discarded")
        self.state["pending"].append({
            "key": key,
            "text": str(message)[:3500],
            "created_at": _now(),
            "attempts": 0,
            "next_attempt_at": 0
        })
        _atomic_write(self.path, self.state)
        return True

    def flush(self, *, now: float | None = None, max_messages: int = 5) -> int:
        """Flush pending alerts to Telegram if network credentials are provided."""
        if not self.enabled or not self._token or not self._chat_id:
            return 0
        current = time.time() if now is None else now
        delivered = 0
        for item in list(self.state["pending"]):
            if delivered >= max_messages:
                break
            if float(item.get("next_attempt_at", 0)) > current:
                continue
            try:
                response = self._sender(
                    f"https://api.telegram.org/bot{self._token}/sendMessage",
                    json={
                        "chat_id": self._chat_id,
                        "text": item["text"],
                        "parse_mode": "Markdown",
                        "disable_web_page_preview": True
                    },
                    timeout=8,
                )
                if response.status_code != 200 or not response.json().get("ok"):
                    raise RuntimeError(f"Telegram rejected alert (HTTP {response.status_code})")
            except Exception:
                item["attempts"] = int(item.get("attempts", 0)) + 1
                item["next_attempt_at"] = current + min(300, 5 * (2 ** min(6, item["attempts"])))
                _atomic_write(self.path, self.state)
                break
            self.state["pending"].remove(item)
            self.state["delivered"] = (self.state["delivered"] + [item["key"]])[-2000:]
            _atomic_write(self.path, self.state)
            delivered += 1
        return delivered


# ==============================================================================
# 17 Institutional Telegram Alert Formatters (Phase 01)
# ==============================================================================

def signal_alert(row: dict) -> str:
    """1. Confirmed trade signal pending retest validation."""
    d = row.get("decision", {})
    advanced = row.get("advanced") or {}
    fundamental = row.get("fundamental") or {}
    conf = float(d.get("confidence", 0.0))
    score = (row.get("market") or {}).get("total", "N/A")
    return (
        f"🎯 *V2.0 CONFIRMED SIGNAL — PENDING RETEST*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{row.get('symbol')}` | *Interval:* `1h`\n"
        f"• *Signal:* *{d.get('signal')}* | *Confidence:* `{conf:.2f}%`\n"
        f"• *Market Score:* `{score}`\n"
        f"• *Candle Close:* `{row.get('latest_primary_close')}`\n"
        f"• *Strategy Reason:* {str(d.get('reason', 'N/A'))[:300]}\n"
        f"• *Advanced SMC/Orderflow:* `{advanced.get('signal', 'N/A')}`\n"
        f"• *Fundamental Context:* `{fundamental.get('signal', 'NEUTRAL')}` (OBSERVE ONLY)\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏳ *Status:* Awaiting original pullback/retest + lower-TF confirmation.\n"
        f"⚠️ *PAPER SIMULATION ONLY — No exchange order placed.*"
    )


def retest_alert(pending: dict, price: float) -> str:
    """2. Pullback / retest level reached."""
    sym = pending.get("symbol")
    sig = pending.get("signal")
    anchor = pending.get("anchor")
    return (
        f"🔄 *V2.0 PENDING RETEST REACHED*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{sym}` | *Direction:* *{sig}*\n"
        f"• *Current Price:* `{price:.6g} USDT`\n"
        f"• *Anchor Level:* `{anchor}`\n"
        f"• *Status:* Pullback retest zone touched; evaluating entry confirmation.\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ *Virtual PAPER only — Entry gate active.*"
    )


def open_alert(position: dict, plan: Optional[dict] = None) -> str:
    """3. Confirmed PAPER trade entry (BUY or synthetic SELL)."""
    trade_id = position.get("trade_id", 1)
    sym = position.get("symbol", "BTCUSDT")
    sig = position.get("signal", "BUY")
    entry = float(position.get("entry_price", 0.0))
    qty = float(position.get("position_size", 0.0))
    pos_val = float(position.get("position_value_usdt", entry * qty) if position.get("position_value_usdt") else entry * qty)
    sl = float(position.get("stop_loss", 0.0))
    tp = float(position.get("take_profit", 0.0))
    fee = float(position.get("entry_fee", 0.0))
    conf = float(position.get("confidence", 0.0))

    # Risk metrics from plan or position
    plan_dict = plan or {}
    risk_amt = float(plan_dict.get("modeled_risk_usdt", position.get("modeled_risk_usdt", abs(entry - sl) * qty)))
    risk_pct = float(plan_dict.get("modeled_risk_pct", position.get("modeled_risk_pct", 0.019)) * 100)
    gross_rr = float(plan_dict.get("risk_reward", position.get("gross_rr", position.get("risk_reward", 2.0))))
    net_rr = float(plan_dict.get("net_risk_reward", position.get("net_rr", gross_rr * 0.92)))

    icon = "🟢" if sig == "BUY" else "🔴"
    side_desc = "LONG (BUY)" if sig == "BUY" else "SYNTHETIC SHORT (SELL)"

    return (
        f"{icon} *V2.0 PAPER TRADE OPENED #{trade_id}*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{sym}` | *Side:* *{side_desc}*\n"
        f"• *Entry Price:* `{entry:.6g} USDT`\n"
        f"• *Quantity:* `{qty:.6g}` | *Position Value:* `{pos_val:.2f} USDT`\n"
        f"• *Initial Stop Loss:* `{sl:.6g} USDT`\n"
        f"• *Initial Take Profit:* `{tp:.6g} USDT`\n"
        f"• *Modeled Risk Amount:* `{risk_amt:.2f} USDT` (`{risk_pct:.2f}%`)\n"
        f"• *Gross R:R:* `{gross_rr:.2f}` | *Net R:R (fee-adjusted):* `{net_rr:.2f}`\n"
        f"• *Modeled Entry Fee:* `{fee:.4f} USDT` (10 bps)\n"
        f"• *Signal Confidence:* `{conf:.2f}%`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🛡️ *Cost-Adjusted BE & Trailing Stops Active.*\n"
        f"⚠️ *PAPER SIMULATION ONLY — No real capital at risk.*"
    )


def partial_tp_alert(position: dict, snapshot: dict, price: float, event: dict) -> str:
    """4. Partial take-profit execution (TP1 / TP2)."""
    trade_id = position.get("trade_id")
    sym = position.get("symbol", "BTCUSDT")
    sig = position.get("signal", "BUY")
    tranche = event.get("tranche", "TP1")
    closed_qty = float(event.get("quantity", 0.0))
    realized = float(event.get("realized_pnl", 0.0))
    rem_qty = float(position.get("remaining_position_size", 0.0))
    equity = float(snapshot.get("equity", 10000.0))

    return (
        f"✨ *V2.0 PARTIAL TAKE-PROFIT ({tranche}) #{trade_id}*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{sym}` | *Side:* *{sig}*\n"
        f"• *Exit Fill Price:* `{price:.6g} USDT`\n"
        f"• *Tranche Quantity Closed:* `{closed_qty:.6g}`\n"
        f"• *Realized Profit:* `+{realized:.4f} USDT`\n"
        f"• *Remaining Open Quantity:* `{rem_qty:.6g}`\n"
        f"• *Updated Account Equity:* `{equity:.2f} USDT`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📈 *Remaining position protected by dynamic trailing logic.*"
    )


def breakeven_alert(position: dict, snapshot: dict, price: float, event: dict) -> str:
    """5. Cost-adjusted break-even stop loss activation."""
    trade_id = position.get("trade_id")
    sym = position.get("symbol", "BTCUSDT")
    new_sl = float(event.get("new_stop", position.get("stop_loss", price)))
    entry = float(position.get("entry_price", price))

    return (
        f"🛡️ *COST-ADJUSTED BREAK-EVEN ACTIVATED #{trade_id}*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{sym}` | *Trigger Price:* `{price:.6g} USDT`\n"
        f"• *Original Entry Fill:* `{entry:.6g} USDT`\n"
        f"• *New Protected Stop:* `{new_sl:.6g} USDT`\n"
        f"• *Cost Buffer:* Covers round-trip fees (20 bps) + slippage (10 bps)\n"
        f"• *Modeled Net Guarantee:* Realized P&L if stopped >= 0.000000 USDT\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔒 *Downside risk eliminated under modeled execution.*"
    )


def trailing_stop_alert(position: dict, snapshot: dict, price: float, event: dict) -> str:
    """6. Dynamic trailing stop price ratchet update."""
    trade_id = position.get("trade_id")
    sym = position.get("symbol", "BTCUSDT")
    new_sl = float(event.get("new_stop", position.get("stop_loss", price)))
    locked_pnl = float(event.get("locked_profit", 0.0))

    return (
        f"📈 *TRAILING STOP RATCHETED #{trade_id}*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{sym}` | *Current Price:* `{price:.6g} USDT`\n"
        f"• *New Trailing Stop:* `{new_sl:.6g} USDT`\n"
        f"• *Estimated Locked Profit:* `+{locked_pnl:.2f} USDT`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🚀 *Locking in profit while letting runner position advance.*"
    )


def close_alert(trade: dict, snapshot: Optional[dict] = None) -> str:
    """7. Final trade closure report with full financial P&L accounting."""
    trade_id = trade.get("trade_id")
    sym = trade.get("symbol", "BTCUSDT")
    sig = trade.get("signal", "BUY")
    reason = trade.get("close_reason", "MANUAL_EXIT")
    entry = float(trade.get("entry_price", 0.0))
    exit_p = float(trade.get("exit_price", 0.0))
    gross_pnl = float(trade.get("gross_realized_pnl", 0.0))
    fees = float(trade.get("total_fees", 0.0))
    net_pnl = float(trade.get("realized_pnl", gross_pnl - fees))
    duration = int(trade.get("duration_seconds", 0))

    snap = snapshot or {}
    balance = float(snap.get("balance", 10000.0))
    equity = float(snap.get("equity", balance))
    initial = float(snap.get("initial_balance", 10000.0))
    roi = ((equity - initial) / initial) * 100 if initial > 0 else 0.0

    icon = "🏆" if net_pnl > 0 else ("⚖️" if abs(net_pnl) < 0.01 else "🛑")
    pnl_sign = "+" if net_pnl > 0 else ""

    return (
        f"{icon} *V2.0 PAPER TRADE CLOSED #{trade_id}*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{sym}` | *Direction:* *{sig}*\n"
        f"• *Closure Reason:* `{reason}`\n"
        f"• *Entry Fill:* `{entry:.6g} USDT`\n"
        f"• *Exit Fill:* `{exit_p:.6g} USDT`\n"
        f"• *Duration:* `{duration}`s (`{duration // 60}`m)\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 *Gross Realized P&L:* `{pnl_sign}{gross_pnl:.4f} USDT`\n"
        f"💸 *Total Modeled Fees:* `-{fees:.4f} USDT`\n"
        f"💵 *Net Realized P&L:* *`{pnl_sign}{net_pnl:.4f} USDT`*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 *Virtual Balance:* `{balance:.2f} USDT`\n"
        f"💼 *Virtual Equity:* `{equity:.2f} USDT`\n"
        f"📈 *Session Total ROI:* `{roi:+.2f}%`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ *PAPER SIMULATION ONLY — No exchange balance affected.*"
    )


def position_summary_alert(position: dict, snapshot: dict, price: float) -> str:
    """8. Periodic open-position summary (15-minute cadence)."""
    trade_id = position.get("trade_id")
    sym = position.get("symbol", "BTCUSDT")
    sig = position.get("signal", "BUY")
    entry = float(position.get("entry_price", 0.0))
    qty = float(position.get("remaining_position_size", position.get("position_size", 0.0)))
    sl = float(position.get("stop_loss", 0.0))
    tp = float(position.get("take_profit", 0.0))
    unrealized = float(snapshot.get("unrealized_pnl", 0.0))
    equity = float(snapshot.get("equity", 10000.0))
    be_active = "YES" if position.get("breakeven_active") else "NO"

    return (
        f"⏱️ *V2.0 OPEN POSITION SUMMARY #{trade_id}*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{sym}` | *Direction:* *{sig}*\n"
        f"• *Current Price:* `{price:.6g} USDT`\n"
        f"• *Entry Fill:* `{entry:.6g} USDT`\n"
        f"• *Current Stop Loss:* `{sl:.6g} USDT`\n"
        f"• *Take Profit:* `{tp:.6g} USDT`\n"
        f"• *Remaining Qty:* `{qty:.6g}`\n"
        f"• *Cost-Adjusted BE:* `{be_active}`\n"
        f"• *Unrealized P&L:* `{unrealized:+.4f} USDT`\n"
        f"• *Virtual Equity:* `{equity:.2f} USDT`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🤖 *Active monitoring running on 60s cadence.*"
    )


def position_alert(position: dict, snapshot: dict, price: float, *, label: str = "UPDATE", event: Optional[dict] = None) -> str:
    """Dispatcher for dynamic position events."""
    evt = event or {}
    kind = str(evt.get("type", label)).upper()
    if "BREAK_EVEN" in kind:
        return breakeven_alert(position, snapshot, price, evt)
    if "PARTIAL_TP" in kind:
        return partial_tp_alert(position, snapshot, price, evt)
    if "TRAILING_STOP" in kind:
        return trailing_stop_alert(position, snapshot, price, evt)

    # General position update fallback
    return position_summary_alert(position, snapshot, price)


def connection_failure_alert(symbol: str, trade_id: Any, error: str) -> str:
    """16. Market data connection failure warning."""
    return (
        f"⚠️ *CRITICAL: MARKET DATA UNAVAILABLE*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{symbol}` | *Active Trade:* `#{trade_id}`\n"
        f"• *Error:* `{error[:250]}`\n"
        f"• *Risk Implication:* SL/TP cannot be evaluated while feed is interrupted.\n"
        f"• *Action:* Engine is applying exponential backoff and recording gap latency.\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Inspect host internet connection and Binance API reachability."
    )


def connection_recovered_alert(symbol: str, trade_id: Any, duration_s: float) -> str:
    """16b. Market data feed restoration."""
    return (
        f"✅ *MARKET DATA FEED RESTORED*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{symbol}` | *Active Trade:* `#{trade_id}`\n"
        f"• *Interruption Duration:* `{duration_s:.1f}`s\n"
        f"• *Status:* Fresh quotes acquired; synthetic SL/TP monitoring resumed.\n"
        f"• *Reconciliation:* Gap latency recorded in trade journal.\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Position protection is fully operational."
    )


def shutdown_warning_alert(position: dict) -> str:
    """17. Runtime shutdown warning when a position is open."""
    trade_id = position.get("trade_id")
    sym = position.get("symbol", "BTCUSDT")
    sig = position.get("signal", "BUY")
    sl = position.get("stop_loss")
    tp = position.get("take_profit")
    return (
        f"🚨 *CRITICAL: BOT PROCESS STOPPED WITH OPEN POSITION*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{sym}` | *Trade ID:* `#{trade_id}`\n"
        f"• *Direction:* *{sig}*\n"
        f"• *Unprotected SL:* `{sl}` | *TP:* `{tp}`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ *WARNING: Local SL/TP monitoring is NOT active while process is offline!*\n"
        f"To resume protection: run `start_paper_bot.bat` with `--resume` immediately."
    )


def invalidation_alert(symbol: str, signal: str, price: float, reason: str) -> str:
    """Signal invalidation alert."""
    return (
        f"❌ *V2.0 SIGNAL INVALIDATED*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{symbol}` | *Prior Direction:* *{signal}*\n"
        f"• *Invalidation Price:* `{price:.6g} USDT`\n"
        f"• *Reason:* {reason[:300]}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Status: Structure invalidated. Entry cancelled. Awaiting new setup.\n"
        f"Virtual PAPER only — no order placed."
    )


def confirmed_entry_alert(symbol: str, signal: str, price: float, reason: str = "") -> str:
    """Confirmed entry alert for watchlist."""
    return (
        f"✅ *V2.0 WATCHLIST ENTRY CONFIRMED*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{symbol}` | *Direction:* *{signal}*\n"
        f"• *Confirmation Price:* `{price:.6g} USDT`\n"
        f"• *Status:* Pullback confirmed; recovery gate reached.\n"
        f"• *Details:* {reason[:300] if reason else 'Multi-stage validation passed.'}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 *Market Intelligence Watchlist notification only — NOT in trading universe.*"
    )


def confidence_shift_alert(symbol: str, a: Any, b: Any, c: Any, d: Any) -> str:
    """Significant confidence shift on watched coin."""
    if isinstance(a, str):
        signal = a
        old_conf = float(b)
        new_conf = float(c)
        price = float(d)
    else:
        old_conf = float(a)
        new_conf = float(b)
        signal = str(c)
        price = float(d)
    diff = new_conf - old_conf
    diff_str = f"{diff:+.1f}%"
    return (
        f"⚡ *V2.0 MATERIAL CONFIDENCE SHIFT (WATCHLIST CONFIDENCE SHIFT)*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• *Symbol:* `{symbol}` | *Signal:* *{signal}*\n"
        f"• *Confidence:* `{old_conf:.1f}%` ➔ *`{new_conf:.1f}%`* ({diff_str})\n"
        f"• *Price:* `{price:.6g} USDT`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Virtual PAPER intelligence only."
    )


def stale_data_alert(symbol: str, age_seconds: float) -> str:
    """Stale market data alert."""
    return (
        f"⚠️ *V2.0 STALE MARKET DATA ALERT (DATA FRESHNESS WARNING)*\n"
        f"• *Symbol:* `{symbol}` | *Data Age:* `{age_seconds:.0f}s` (`{age_seconds:.1f}s`)\n"
        f"• *Status:* Market data delayed. Signals suspended until fresh candles arrive.\n"
        f"• *Action:* Entry gates frozen until fresh candles are confirmed."
    )


def gap_recovery_alert(symbol: str, gap_duration_seconds: float, candles_reconciled: int = 1) -> str:
    """Monitoring gap recovery notice."""
    return (
        f"🔄 *V2.0 MONITORING GAP RECOVERED*\n"
        f"• *Symbol:* `{symbol}` | *Gap Duration:* `{gap_duration_seconds:.1f}s`\n"
        f"• *Candles Reconciled:* `{candles_reconciled}`\n"
        f"• *Status:* Market stream synchronized. Monitoring resumed."
    )
