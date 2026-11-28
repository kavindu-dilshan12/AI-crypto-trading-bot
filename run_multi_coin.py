"""S6.3 multi-coin PAPER entry point. No real-money exchange order capability.

Usage: python run_multi_coin.py --scan-once --symbols BTCUSDT,ETHUSDT,SOLUSDT
       python run_multi_coin.py --paper --symbols BTCUSDT,ETHUSDT,SOLUSDT --data-dir paper_sessions/session_001
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile


def _safe_session_directory(raw: str, *, resume: bool, symbols: tuple[str, ...], short: bool) -> Path:
    project = Path(__file__).resolve().parent
    path = Path(raw).expanduser().resolve()
    if path == project or path == project.parent:
        raise ValueError("A dedicated isolated session directory is required")
    protected = [project / x for x in ("data", "data_pilot", ".git", ".venv")]
    if any(path == p.resolve() or p.resolve() in path.parents for p in protected):
        raise ValueError("Refusing canonical/historical data or development directories")
    if any(part.lower().startswith("data_pilot") for part in path.parts):
        # Historical pilot dirs are reserved; choose paper_sessions/<unique-name>.
        raise ValueError("Reserved data_pilot path; use a new paper_sessions directory")
    marker = path / "session_config.json"
    if resume:
        if not marker.is_file():
            raise ValueError("--resume requires an existing session_config.json")
        config = json.loads(marker.read_text(encoding="utf-8"))
        if config.get("mode") != "PAPER_ONLY" or tuple(config.get("symbols", [])) != symbols or config.get("allow_short") is not short:
            raise ValueError("Resume config mismatch: watchlist/short mode must match original session")
    else:
        if path.exists() and any(path.iterdir()):
            raise ValueError("Fresh session directory is not empty; use a NEW path or explicit --resume")
        path.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"mode": "PAPER_ONLY", "symbols": symbols,
                                      "allow_short": short, "schema_version": 1}, indent=2), encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="S6.3 multi-coin PAPER-only monitor and Telegram alerts")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scan-once", action="store_true", help="One market-data-only analysis scan; no paper trade")
    mode.add_argument("--paper", action="store_true", help="Run continuous local PAPER-only monitor")
    parser.add_argument("--symbols", required=True, help="Explicit 1–8 USDT symbols, e.g. BTCUSDT,ETHUSDT,SOLUSDT")
    parser.add_argument("--data-dir", help="NEW isolated PAPER session folder (required for --paper)")
    parser.add_argument("--resume", action="store_true", help="Resume same session and existing PAPER position")
    parser.add_argument("--paper-short", action="store_true", help="Opt in to simulated PAPER SHORT, also requires BOT_ALLOW_SYNTHETIC_SELL=true")
    parser.add_argument("--no-telegram", action="store_true", help="Explicitly disable Telegram (for local testing only)")
    parser.add_argument("--scan-seconds", type=float, default=60.0, help="Interval between watchlist scans")
    parser.add_argument("--alert-minutes", type=float, default=15.0, help="Open PAPER position summary interval")
    parser.add_argument("--dynamic-autotrade", action="store_true", help="Enable automatic PAPER execution for dynamic watchlist coins")
    args = parser.parse_args()

    try:
        from multi_coin.watchlist import parse_symbols
        symbols = parse_symbols(args.symbols)
        if args.scan_once:
            if args.paper_short or args.resume or args.data_dir:
                parser.error("--scan-once cannot change PAPER mode or session state")
            with tempfile.TemporaryDirectory(prefix="s63_scan_") as temp:
                os.environ["BOT_DATA_DIR"] = temp
                os.environ["BOT_ALLOW_SYNTHETIC_SELL"] = "false"
                # Imports already performed by parse_symbols load settings; temporary
                # folder is used for any incidental non-financial initialization.
                from main import run_analysis
                from multi_coin.selection import fetch_symbol_candles, rank_candidates
                rows = []
                for symbol in symbols:
                    try:
                        result = run_analysis(refresh=False, fundamental=None,
                                              mtf_data_override=fetch_symbol_candles(symbol))
                        rows.append({**result, "symbol": symbol})
                        print(f"{symbol}: {result['decision'].get('signal')} | confidence {result['decision'].get('confidence')} | fresh={result['data_fresh']}")
                    except Exception as exc:
                        print(f"{symbol}: scan unavailable ({type(exc).__name__}: {exc})")
                ranked = rank_candidates(rows, allow_short=True)
                if ranked:
                    top = ranked[0]
                    print(f"Top directional candidate (NOT an approved trade): {top['symbol']} ({top['decision'].get('signal')})")
                else:
                    print("Top directional candidate (NOT an approved trade): NONE")
                scan_succeeded = bool(rows)
            return 0 if scan_succeeded else 2
        if not args.data_dir:
            parser.error("--paper requires --data-dir")
        if args.scan_seconds < 30 or args.alert_minutes < 1:
            parser.error("scan-seconds must be >=30 and alert-minutes >=1")
        explicit_short_env = os.environ.get("BOT_ALLOW_SYNTHETIC_SELL", "").lower() in {"true", "1", "yes", "on"}
        if args.paper_short and not explicit_short_env:
            parser.error("--paper-short also requires explicit session env BOT_ALLOW_SYNTHETIC_SELL=true")
        allow_short = bool(args.paper_short and explicit_short_env)
        if not args.no_telegram and (not os.getenv("BOT_TELEGRAM_TOKEN") or not os.getenv("BOT_TELEGRAM_CHAT_ID")):
            parser.error("Set BOT_TELEGRAM_TOKEN and BOT_TELEGRAM_CHAT_ID in session environment, or use --no-telegram")
        # Always override inherited paths; no original .env or canonical data can
        # redirect this runner's paper files.
        path = _safe_session_directory(args.data_dir, resume=args.resume, symbols=symbols, short=allow_short)
        os.environ["BOT_DATA_DIR"] = str(path)
        os.environ["BOT_ALLOW_SYNTHETIC_SELL"] = "true" if allow_short else "false"
        # Paper realism defaults. Shell overrides remain possible.
        for k, v in {"BOT_TRADING_COSTS_ENABLED": "true", "BOT_FEE_RATE": "0.001",
                     "BOT_SPREAD_ENABLED": "true", "BOT_SPREAD_BPS": "5",
                     "BOT_SLIPPAGE_ENABLED": "true", "BOT_SLIPPAGE_BPS": "5"}.items():
            os.environ.setdefault(k, v)
        from multi_coin.telegram import TelegramOutbox
        from multi_coin.runner import MultiCoinPaperRunner
        telegram = TelegramOutbox(path / "telegram_outbox.json",
                                  token=os.getenv("BOT_TELEGRAM_TOKEN", ""),
                                  chat_id=os.getenv("BOT_TELEGRAM_CHAT_ID", ""),
                                  enabled=not args.no_telegram)
        runner = MultiCoinPaperRunner(directory=path, symbols=symbols, allow_short=allow_short,
                                      telegram=telegram, scan_seconds=args.scan_seconds,
                                      alert_minutes=args.alert_minutes,
                                      dynamic_autotrade=args.dynamic_autotrade)
        runner.run()
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"S6.3 SAFE START REJECTED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
