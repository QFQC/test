import math
import numpy as np
import pandas as pd


def calculate_performance(equity_curve, trades, initial_cash):
    if not equity_curve:
        raise ValueError("净值曲线为空")
    if not math.isfinite(float(initial_cash)) or initial_cash <= 0:
        raise ValueError("初始资金必须是有限正数")

    values = pd.Series([float(x["equity"]) for x in equity_curve], dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("净值数据包含非有限值或非正值")

    total_return = values.iloc[-1] / initial_cash - 1
    # The first equity point is the first session's close, so include the
    # initial-cash-to-first-close return as a trading-period observation.
    periods = len(values)
    annualized = (
        (values.iloc[-1] / initial_cash) ** (252 / periods) - 1
        if periods else 0.0
    )

    running_max = pd.concat(
        [pd.Series([float(initial_cash)]), values],
        ignore_index=True,
    ).cummax().iloc[1:]
    drawdown = values.reset_index(drop=True) / running_max.reset_index(drop=True) - 1
    max_drawdown = float(drawdown.min())

    returns = values.pct_change().fillna(values.iloc[0] / initial_cash - 1)
    sharpe = None
    if len(returns) > 1 and returns.std(ddof=1) > 0:
        sharpe = float(returns.mean() / returns.std(ddof=1) * math.sqrt(252))

    closed = [t for t in trades if t.get("pnl") is not None]
    win_rate = None
    pl_ratio = None
    if closed:
        wins = [t["pnl"] for t in closed if t["pnl"] > 0]
        losses = [-t["pnl"] for t in closed if t["pnl"] < 0]
        win_rate = len(wins) / len(closed)
        if losses:
            pl_ratio = sum(wins) / len(wins) / (sum(losses) / len(losses)) if wins else 0.0
        elif wins:
            pl_ratio = None

    return {
        "total_return": float(total_return),
        "annualized_return": float(annualized),
        "max_drawdown": max_drawdown,
        "sharpe_ratio": sharpe,
        "win_rate": win_rate,
        "profit_loss_ratio": pl_ratio,
    }
