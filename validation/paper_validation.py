from __future__ import annotations

from config.settings import (
    INITIAL_PAPER_BALANCE,
    PAPER_STATE_FILE,
    VALIDATION_MAX_DRAWDOWN,
    VALIDATION_MIN_EXPECTANCY,
    VALIDATION_MIN_PROFIT_FACTOR,
    VALIDATION_MIN_ROI,
    VALIDATION_MIN_RUNTIME_HOURS,
    VALIDATION_MIN_TRADES,
)
from paper_trading.engine import PaperTradingEngine
from validation.runtime_tracker import RuntimeTracker


def evaluate_paper_performance(paper: PaperTradingEngine, runtime_hours: float | None = None) -> dict:
    stats = paper.get_statistics()
    if runtime_hours is None:
        runtime_hours = float(RuntimeTracker().snapshot().get("active_hours", 0.0) or 0.0)

    checks = {
        "runtime": {
            "passed": runtime_hours >= VALIDATION_MIN_RUNTIME_HOURS,
            "value": round(runtime_hours, 2),
            "target": f">= {VALIDATION_MIN_RUNTIME_HOURS:.1f} active hours",
        },
        "trades": {
            "passed": stats["total_trades"] >= VALIDATION_MIN_TRADES,
            "value": stats["total_trades"],
            "target": f">= {VALIDATION_MIN_TRADES}",
        },
        "profit_factor": {
            "passed": stats["profit_factor"] >= VALIDATION_MIN_PROFIT_FACTOR,
            "value": stats["profit_factor"],
            "target": f">= {VALIDATION_MIN_PROFIT_FACTOR:.2f}",
        },
        "max_drawdown": {
            "passed": stats["max_drawdown"] <= VALIDATION_MAX_DRAWDOWN,
            "value": stats["max_drawdown"],
            "target": f"<= {VALIDATION_MAX_DRAWDOWN:.2f}%",
        },
        "expectancy": {
            "passed": stats["expectancy"] > VALIDATION_MIN_EXPECTANCY,
            "value": stats["expectancy"],
            "target": f"> {VALIDATION_MIN_EXPECTANCY:.2f} USDT/trade",
        },
        "roi": {
            "passed": stats["realized_roi"] > VALIDATION_MIN_ROI,
            "value": stats["realized_roi"],
            "target": f"> {VALIDATION_MIN_ROI:.2f}% realized",
        },
    }
    passed = sum(1 for item in checks.values() if item["passed"])
    return {
        "ready": passed == len(checks),
        "passed_checks": passed,
        "total_checks": len(checks),
        "checks": checks,
        "stats": stats,
        "runtime_hours": runtime_hours,
        "minimum_runtime_hours": VALIDATION_MIN_RUNTIME_HOURS,
        "runtime_hours_remaining": max(0.0, VALIDATION_MIN_RUNTIME_HOURS - runtime_hours),
        "minimum_trades": VALIDATION_MIN_TRADES,
        "trades_remaining": max(0, VALIDATION_MIN_TRADES - stats["total_trades"]),
    }


def print_validation_report(report: dict) -> None:
    stats = report["stats"]
    print("=" * 72)
    print("PAPER VALIDATION REPORT")
    print("=" * 72)
    print(f"Active runtime    : {report['runtime_hours']:.2f} hours")
    print(f"Closed trades     : {stats['total_trades']}")
    print(f"Win rate          : {stats['win_rate']:.2f}%")
    pf = stats["profit_factor"]
    print(f"Profit factor     : {'inf' if pf == float('inf') else f'{pf:.2f}'}")
    print(f"Expectancy        : {stats['expectancy']:+.4f} USDT/trade")
    print(f"Max drawdown      : {stats['max_drawdown']:.2f}%")
    print(f"Equity ROI        : {stats['roi']:+.2f}% / Equity {stats['equity']:.2f} USDT")
    print(f"Realized ROI      : {stats['realized_roi']:+.2f}%")
    print("-" * 72)
    for name, check in report["checks"].items():
        mark = "PASS" if check["passed"] else "WAIT"
        print(f"{mark:>4} | {name:<14} | value={check['value']} | target {check['target']}")
    print("-" * 72)
    print("Status            : " + ("PAPER GATES PASSED" if report["ready"] else "KEEP PAPER TRADING"))
    if report["runtime_hours_remaining"] > 0:
        print(f"Runtime remaining : {report['runtime_hours_remaining']:.2f} active hours")
    if report["trades_remaining"]:
        print(f"Trades remaining  : {report['trades_remaining']} before minimum sample size")
    print("Passing these gates does not automatically enable real-money trading.")
    print("=" * 72)


def main() -> None:
    paper = PaperTradingEngine(initial_balance=INITIAL_PAPER_BALANCE, state_file=PAPER_STATE_FILE)
    print_validation_report(evaluate_paper_performance(paper))


if __name__ == "__main__":
    main()
