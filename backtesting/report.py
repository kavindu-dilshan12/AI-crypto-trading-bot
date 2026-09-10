from __future__ import annotations


def _pf(value) -> str:
    return "inf" if value == float("inf") else f"{float(value):.2f}"


def show(report: dict) -> None:
    print("\n" + "=" * 72)
    print("NO-LOOKAHEAD BACKTEST REPORT")
    print("=" * 72)
    print(f"Initial Balance : {report.get('initial_balance', 0.0):.2f} USDT")
    print(f"Final Balance   : {report.get('final_balance', 0.0):.2f} USDT")
    print(f"Net Profit      : {report.get('profit_amount', 0.0):+.2f} USDT")
    print(f"ROI             : {report.get('profit', 0.0):+.2f}%")
    print("-" * 72)
    print(
        f"Trades {report.get('trades', 0)} | Long {report.get('long_trades', 0)} | "
        f"Short {report.get('short_trades', 0)} | Wins {report.get('wins', 0)} | "
        f"Losses {report.get('losses', 0)} | BE {report.get('breakevens', 0)}"
    )
    print(f"Win Rate        : {report.get('win_rate', 0.0):.2f}%")
    print(f"Profit Factor   : {_pf(report.get('profit_factor', 0.0))}")
    print(f"Expectancy      : {report.get('expectancy', 0.0):+.4f} USDT/trade")
    print(f"Expectancy %    : {report.get('expectancy_percent', 0.0):+.5f}%/trade")
    print(f"Average R       : {report.get('average_r', 0.0):+.4f} R/trade")
    print(f"Average Win     : {report.get('average_win', 0.0):+.4f} USDT")
    print(f"Average Loss    : {report.get('average_loss', 0.0):+.4f} USDT")
    print(f"Best Trade      : {report.get('best_trade', 0.0):+.4f}%")
    print(f"Worst Trade     : {report.get('worst_trade', 0.0):+.4f}%")
    print(f"Max Drawdown    : {report.get('max_drawdown', 0.0):.2f}%")
    print("=" * 72)
