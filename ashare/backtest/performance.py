import math
import numpy as np
import pandas as pd


def calculate_performance(equity_curve, trades, initial_cash, fills=None):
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
    daily_std = float(returns.std(ddof=1)) if len(returns) > 1 else None
    volatility = daily_std * math.sqrt(252) if daily_std is not None else None
    sharpe = None
    if daily_std is not None and daily_std > 0:
        sharpe = float(returns.mean() / daily_std * math.sqrt(252))
    calmar = annualized / abs(max_drawdown) if max_drawdown < 0 else None

    gross_traded = 0.0
    trading_costs = 0.0
    for fill in list(fills or []):
        values_to_check = (
            fill.gross_amount, fill.commission, fill.stamp_duty,
            fill.transfer_fee, fill.slippage,
        )
        if any(not math.isfinite(float(value)) or float(value) < 0 for value in values_to_check):
            raise ValueError("成交金额、佣金、税费和滑点必须是有限非负数")
        gross_traded += float(fill.gross_amount)
        trading_costs += sum(float(value) for value in values_to_check[1:])
    average_equity = (float(initial_cash) + float(values.sum())) / (len(values) + 1)
    if not all(math.isfinite(value) for value in (gross_traded, trading_costs, average_equity)):
        raise ValueError("成交额、交易成本或平均权益超出有限数值范围")
    turnover = gross_traded / average_equity if average_equity > 0 else None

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
        "annualized_volatility": volatility,
        "sharpe_ratio": sharpe,
        "calmar_ratio": calmar,
        "turnover": float(turnover) if turnover is not None else None,
        "total_trading_costs": float(trading_costs),
        "win_rate": win_rate,
        "profit_loss_ratio": pl_ratio,
    }
