"""Robustness diagnostics for A-share backtest results.

This module is deliberately separate from the execution engine. Pure analysis
functions consume an existing BacktestResult; scenario functions explicitly
rerun the supplied BacktestConfig through the normal backtest engine.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
import math
from numbers import Real
import statistics
from typing import Any, Mapping, Sequence

from .models import BacktestConfig, BacktestError


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是有限数值")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} 必须是有限数值") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数值")
    return number


def _as_date(value: Any, name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{name} 必须是 YYYY-MM-DD 日期") from exc
    raise ValueError(f"{name} 必须是 date 或 YYYY-MM-DD 字符串")


def _equity_values_with_initial_cash(result: Any, rows) -> list[float]:
    """Include the account's starting cash so first-session P&L is not omitted."""
    values = [float(equity) for _, equity in rows]
    initial_cash = getattr(result, "initial_cash", None)
    if initial_cash is None:
        return values
    cash = _finite_number(initial_cash, "initial_cash")
    if cash <= 0:
        raise ValueError("initial_cash 必须大于 0")
    return [cash, *values]


def _equity_rows(result: Any) -> list[tuple[date, float]]:
    rows = getattr(result, "equity_curve", None)
    if not isinstance(rows, list) or len(rows) < 2:
        raise ValueError("净值曲线至少需要两条记录")
    normalized = []
    seen = set()
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(f"净值曲线第 {index + 1} 条记录格式错误")
        day = _as_date(row.get("trade_date"), f"净值曲线第 {index + 1} 条 trade_date")
        equity = _finite_number(row.get("equity"), f"{day} equity")
        if equity <= 0:
            raise ValueError(f"{day} equity 必须大于 0")
        if day in seen:
            raise ValueError(f"净值曲线存在重复日期：{day}")
        seen.add(day)
        normalized.append((day, equity))
    normalized.sort(key=lambda item: item[0])
    return normalized


def _metric_pack(values: Sequence[float]) -> dict[str, Any]:
    if len(values) < 2:
        return {
            "observations": max(0, len(values) - 1),
            "total_return": None,
            "annualized_return": None,
            "volatility": None,
            "sharpe_ratio": None,
            "max_drawdown": None,
            "win_day_rate": None,
        }
    if any(not math.isfinite(v) or v <= 0 for v in values):
        raise ValueError("净值序列包含非有限值或非正值")
    daily_returns = [values[i] / values[i - 1] - 1.0 for i in range(1, len(values))]
    n = len(daily_returns)
    total = values[-1] / values[0] - 1.0
    annualized = (values[-1] / values[0]) ** (252.0 / n) - 1.0
    peak = values[0]
    max_dd = 0.0
    for value in values:
        peak = max(peak, value)
        max_dd = min(max_dd, value / peak - 1.0)
    volatility = statistics.stdev(daily_returns) * math.sqrt(252.0) if n > 1 else None
    daily_std = statistics.stdev(daily_returns) if n > 1 else 0.0
    sharpe = (statistics.mean(daily_returns) / daily_std * math.sqrt(252.0)
              if daily_std > 0 else None)
    return {
        "observations": n,
        "total_return": total,
        "annualized_return": annualized,
        "volatility": volatility,
        "sharpe_ratio": sharpe,
        "max_drawdown": max_dd,
        "win_day_rate": sum(r > 0 for r in daily_returns) / n,
    }


def analyze_return_distribution(result: Any, *, tail_probability: float = 0.05) -> dict[str, Any]:
    """Describe daily return tails and loss persistence from a result's equity curve."""
    alpha = _finite_number(tail_probability, "tail_probability")
    if not 0 < alpha < 0.5:
        raise ValueError("tail_probability 必须在 (0, 0.5) 范围内")
    rows = _equity_rows(result)
    values = _equity_values_with_initial_cash(result, rows)
    returns = [values[i] / values[i - 1] - 1.0 for i in range(1, len(values))]
    ordered = sorted(returns)
    if not ordered:
        raise ValueError("没有可分析的日收益率")
    index = max(0, min(len(ordered) - 1, math.ceil(alpha * len(ordered)) - 1))
    var = ordered[index]
    tail = [value for value in returns if value <= var]
    worst = min(returns)
    losing_streak = max_streak = 0
    for value in returns:
        if value < 0:
            losing_streak += 1
            max_streak = max(max_streak, losing_streak)
        else:
            losing_streak = 0
    mean = statistics.mean(returns)
    std = statistics.stdev(returns) if len(returns) > 1 else 0.0
    skewness = None
    if std > 0 and len(returns) >= 3:
        skewness = sum(((x - mean) / std) ** 3 for x in returns) / len(returns)
    return {
        "tail_probability": alpha,
        "observations": len(returns),
        "daily_mean_return": mean,
        "daily_median_return": statistics.median(returns),
        "daily_worst_return": worst,
        "historical_var": var,
        "historical_cvar": statistics.mean(tail),
        "max_consecutive_loss_days": max_streak,
        "skewness": skewness,
        "warning": "历史尾部统计不代表未来最大损失；样本较短时估计不稳定。",
    }


def analyze_rolling_stability(result: Any, *, window: int = 63) -> dict[str, Any]:
    """Calculate rolling-window return, volatility, Sharpe and drawdown statistics."""
    if not isinstance(window, int) or isinstance(window, bool) or window < 2:
        raise ValueError("window 必须是至少 2 的整数交易日")
    rows = _equity_rows(result)
    if len(rows) <= window:
        raise ValueError(f"净值记录不足：至少需要 {window + 1} 个交易日")
    rolling = []
    for end in range(window, len(rows)):
        segment = rows[end - window:end + 1]
        metrics = _metric_pack([item[1] for item in segment])
        rolling.append({
            "start_date": segment[0][0].isoformat(),
            "end_date": segment[-1][0].isoformat(),
            **metrics,
        })
    def values(key):
        return [float(row[key]) for row in rolling if row.get(key) is not None
                and math.isfinite(float(row[key]))]
    summary = {}
    for key in ("total_return", "annualized_return", "volatility", "sharpe_ratio", "max_drawdown"):
        samples = values(key)
        summary[key] = {
            "mean": statistics.mean(samples) if samples else None,
            "median": statistics.median(samples) if samples else None,
            "min": min(samples) if samples else None,
            "max": max(samples) if samples else None,
            "observations": len(samples),
        }
    positive = [x for x in values("total_return") if x > 0]
    summary["positive_window_rate"] = len(positive) / len(rolling)
    return {"window_trading_days": window, "window_count": len(rolling),
            "summary": summary, "windows": rolling}


def analyze_regime_performance(result: Any,
                               regime_periods: Mapping[str, Sequence[Any]]) -> dict[str, Any]:
    """Analyze caller-labelled market regimes; labels are never inferred from strategy NAV."""
    if not isinstance(regime_periods, Mapping) or not regime_periods:
        raise ValueError("regime_periods 必须是非空 mapping")
    rows = _equity_rows(result)
    output = []
    used = set()
    intervals = []
    for name, period in regime_periods.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("市场环境名称必须是非空字符串")
        if isinstance(period, (str, bytes)) or not isinstance(period, Sequence) or len(period) != 2:
            raise ValueError(f"市场环境 {name!r} 必须提供 [start_date, end_date]")
        start = _as_date(period[0], f"{name}.start_date")
        end = _as_date(period[1], f"{name}.end_date")
        if start > end:
            raise ValueError(f"市场环境 {name!r} 起始日期晚于结束日期")
        if any(not (end < old_start or start > old_end) for old_start, old_end in intervals):
            raise ValueError(f"市场环境区间存在日期重叠：{name!r}")
        intervals.append((start, end))
        overlap = used.intersection(day for day, _ in rows if start <= day <= end)
        if overlap:
            raise ValueError(f"市场环境区间重叠，示例日期：{min(overlap)}")
        selected = [(day, value) for day, value in rows if start <= day <= end]
        used.update(day for day, _ in selected)
        if len(selected) < 2:
            metrics = _metric_pack([item[1] for item in selected])
            status = "insufficient_data"
        else:
            metrics = _metric_pack([item[1] for item in selected])
            status = "ok"
        output.append({"regime": name, "start_date": start.isoformat(),
                       "end_date": end.isoformat(), "observed_days": len(selected),
                       "status": status, **metrics})
    return {
        "classification_source": "caller_supplied_date_ranges",
        "periods": output,
        "warning": "市场环境标签由调用方提供；本分析不验证标签的经济含义或分类正确性。",
    }


def run_robustness_scenarios(
    base_config: BacktestConfig,
    *,
    parameter_scenarios: Mapping[str, Sequence[Any]] | None = None,
    cost_multipliers: Sequence[float] = (1.0, 1.5, 2.0),
    slippage_multipliers: Sequence[float] = (1.0, 1.5, 2.0),
    max_runs: int = 100,
) -> dict[str, Any]:
    """Explicitly rerun parameter and transaction-cost/slippage scenarios."""
    if not isinstance(base_config, BacktestConfig):
        raise TypeError("base_config 必须是 BacktestConfig")
    if not isinstance(max_runs, int) or isinstance(max_runs, bool) or not 1 <= max_runs <= 500:
        raise ValueError("max_runs 必须是 1 到 500 的整数")
    parameters = parameter_scenarios or {}
    if not isinstance(parameters, Mapping):
        raise TypeError("parameter_scenarios 必须是 mapping")
    scenarios = []
    for name, candidates in parameters.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("参数名称必须是非空字符串")
        if isinstance(candidates, (str, bytes, Mapping)) or not isinstance(candidates, Sequence) or not candidates:
            raise ValueError(f"参数 {name!r} 必须提供非空候选值序列")
        for value in candidates:
            if isinstance(value, Decimal):
                if not value.is_finite():
                    raise ValueError(f"参数 {name!r} 包含 NaN/Inf")
                raise ValueError(f"参数 {name!r} 的 Decimal 场景值不受支持，请使用 int/float")
            if isinstance(value, (dict, list, tuple, set, complex)):
                raise ValueError(f"参数 {name!r} 的场景值必须是实数或其他标量")
            if isinstance(value, Real):
                try:
                    finite = math.isfinite(float(value))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"参数 {name!r} 包含无效数值") from exc
                if not finite:
                    raise ValueError(f"参数 {name!r} 包含 NaN/Inf")
            params = dict(base_config.strategy_params or {})
            params[name] = value
            scenarios.append((f"parameter:{name}={value}", replace(base_config, strategy_params=params)))

    costs = [_finite_number(x, "cost_multiplier") for x in cost_multipliers]
    slips = [_finite_number(x, "slippage_multiplier") for x in slippage_multipliers]
    if not costs or not slips or any(x < 1.0 or x > 10.0 for x in costs + slips):
        raise ValueError("成本和滑点倍数必须是非空序列，且均在 [1, 10] 范围内")
    for cost in costs:
        for slip in slips:
            config = replace(
                base_config,
                commission_rate=base_config.commission_rate * cost,
                min_commission=base_config.min_commission * cost,
                stamp_duty_rate=base_config.stamp_duty_rate * cost,
                transfer_fee_rate=base_config.transfer_fee_rate * cost,
                slippage_rate=base_config.slippage_rate * slip,
            )
            scenarios.append((f"cost_x{cost:g}_slippage_x{slip:g}", config))
    if len(scenarios) > max_runs:
        raise ValueError(f"场景数 {len(scenarios)} 超过 max_runs={max_runs}")

    from .engine import run_backtest
    results = []
    for name, config in scenarios:
        row = {"scenario": name, "status": "failed"}
        try:
            result = run_backtest(config)
            row.update({
                "status": "ok",
                "total_return": result.total_return,
                "annualized_return": result.annualized_return,
                "max_drawdown": result.max_drawdown,
                "sharpe_ratio": result.sharpe_ratio,
                "win_rate": result.win_rate,
                "profit_loss_ratio": result.profit_loss_ratio,
                "final_equity": result.final_equity,
                "closed_trade_count": sum(1 for trade in result.trades if trade.get("pnl") is not None),
                "commission_rate": config.commission_rate,
                "min_commission": config.min_commission,
                "stamp_duty_rate": config.stamp_duty_rate,
                "transfer_fee_rate": config.transfer_fee_rate,
                "slippage_rate": config.slippage_rate,
                "strategy_params": dict(config.strategy_params or {}),
            })
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
        results.append(row)
    return {
        "method": "robustness_scenarios",
        "scenario_count": len(results),
        "successful_runs": sum(row["status"] == "ok" for row in results),
        "failed_runs": sum(row["status"] != "ok" for row in results),
        "results": results,
        "warning": "场景分析会逐次调用回测引擎并读取其配置的数据源；不应在未确认数据口径时将结果视为实盘预测。",
    }


def analyze_backtest_robustness(result: Any, *, rolling_window: int = 63,
                                tail_probability: float = 0.05,
                                regime_periods: Mapping[str, Sequence[Any]] | None = None) -> dict[str, Any]:
    """Build a pure, non-rerunning robustness report from an existing result."""
    rows = _equity_rows(result)
    output = {
        "method": "result_diagnostics",
        "period": [rows[0][0].isoformat(), rows[-1][0].isoformat()],
        "overall_metrics": _metric_pack(_equity_values_with_initial_cash(result, rows)),
        "return_distribution": analyze_return_distribution(result, tail_probability=tail_probability),
        "rolling_stability": analyze_rolling_stability(result, window=rolling_window),
    }
    if regime_periods is not None:
        output["regime_performance"] = analyze_regime_performance(result, regime_periods)
    output["warning"] = "诊断基于已有回测净值；不替代样本外验证，也不证明策略具有未来稳定性。"
    return output
