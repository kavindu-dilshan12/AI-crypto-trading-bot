from __future__ import annotations


def calculate(results: list[dict], initial_balance: float = 10000.0) -> dict:
    initial_balance = float(initial_balance)
    if not results:
        return {
            "trades": 0, "wins": 0, "losses": 0, "breakevens": 0,
            "win_rate": 0.0, "profit": 0.0, "profit_amount": 0.0,
            "profit_factor": 0.0, "average_win": 0.0, "average_loss": 0.0,
            "best_trade": 0.0, "worst_trade": 0.0, "max_drawdown": 0.0,
            "long_trades": 0, "short_trades": 0, "initial_balance": initial_balance,
            "final_balance": initial_balance, "expectancy": 0.0,
            "expectancy_percent": 0.0, "average_r": 0.0, "gross_profit": 0.0,
            "gross_loss": 0.0,
        }

    profits = [float(t.get("profit", 0.0) or 0.0) for t in results]
    percentages = [float(t.get("percentage", 0.0) or 0.0) for t in results]
    r_values = [float(t.get("r_multiple", 0.0) or 0.0) for t in results]
    wins_values = [p for p in profits if p > 0]
    loss_values = [p for p in profits if p < 0]

    trades = len(results)
    wins = len(wins_values)
    losses = len(loss_values)
    breakevens = trades - wins - losses
    gross_profit = sum(wins_values)
    gross_loss = abs(sum(loss_values))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
    final_balance = float(results[-1].get("balance", initial_balance))
    profit_amount = final_balance - initial_balance
    roi = profit_amount / initial_balance * 100.0 if initial_balance else 0.0

    peak = initial_balance
    max_drawdown = 0.0
    for trade in results:
        balance = float(trade.get("balance", peak))
        peak = max(peak, balance)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - balance) / peak * 100.0)

    return {
        "trades": trades,
        "wins": wins,
        "losses": losses,
        "breakevens": breakevens,
        "win_rate": round(wins / trades * 100.0, 2) if trades else 0.0,
        "profit": round(roi, 4),
        "profit_amount": round(profit_amount, 4),
        "profit_factor": profit_factor,
        "average_win": round(sum(wins_values) / wins, 4) if wins else 0.0,
        "average_loss": round(sum(loss_values) / losses, 4) if losses else 0.0,
        "best_trade": round(max(percentages), 4) if percentages else 0.0,
        "worst_trade": round(min(percentages), 4) if percentages else 0.0,
        "max_drawdown": round(max_drawdown, 4),
        "long_trades": sum(1 for t in results if t.get("signal") == "BUY"),
        "short_trades": sum(1 for t in results if t.get("signal") == "SELL"),
        "initial_balance": round(initial_balance, 4),
        "final_balance": round(final_balance, 4),
        "expectancy": round(sum(profits) / trades, 4) if trades else 0.0,
        "expectancy_percent": round(sum(percentages) / trades, 5) if trades else 0.0,
        "average_r": round(sum(r_values) / trades, 4) if trades else 0.0,
        "gross_profit": round(gross_profit, 4),
        "gross_loss": round(gross_loss, 4),
    }
