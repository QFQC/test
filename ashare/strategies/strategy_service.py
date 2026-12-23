import pandas as pd

from ashare.strategies.strategy_context import StrategyContext
from ashare.strategies.strategy_registry import strategy_registry
from ashare.strategies.strategy_models import (
    StrategyResult,
    StrategySignal,
)
from ashare.strategies.risk_filter import filter_tradeable_stocks
from ashare.strategies.position_sizing import (
    equal_weight,
    normalize_target_weights,
)


def list_strategies(category=None):
    return strategy_registry.list_strategies(category=category)


def run_strategy(
    name,
    context,
    params=None,
    apply_risk_filter=True,
    min_listing_days=60,
    max_position=1.0,
    max_single_weight=0.10,
):
    """
    执行单个策略。

    风险过滤基于 signal_date 当日可用的最新行情快照。
    风险过滤后，对买入信号重新计算等权目标仓位。
    """
    if not isinstance(context, StrategyContext):
        raise TypeError("context 必须是 StrategyContext")

    strategy = strategy_registry.create(
        name,
        **(params or {}),
    )

    result = strategy.run(context)

    if result.execute_date != context.execute_date:
        raise ValueError("策略结果 execute_date 与上下文不一致")

    signals = result.signals

    if any(not isinstance(item, StrategySignal) for item in signals):
        raise TypeError("策略 signals 必须全部为 StrategySignal")

    seen = set()

    for signal in signals:
        if signal.signal_date != context.signal_date:
            raise ValueError("信号日期与上下文日期不一致")

        if signal.execute_date != context.execute_date:
            raise ValueError("信号执行日期与上下文不一致")

        key = signal.code
        if key in seen:
            raise ValueError(
                f"同一股票存在多个信号（包括相反方向）：{key}"
            )
        seen.add(key)

    if not apply_risk_filter:
        return result

    snapshot = context.get_latest_market_data()

    if snapshot.empty:
        result.rejected.extend([
            {
                "code": signal.code,
                "reasons": ["没有可用于风险过滤的行情快照"],
                "checks": {},
            }
            for signal in signals
            if signal.action == "buy"
        ])

        result.signals = [
            signal for signal in signals
            if signal.action != "buy"
        ]
        result.selected_codes = []
        return result

    buy_signals = [
        signal for signal in signals
        if signal.action == "buy"
    ]

    non_buy_signals = [
        signal for signal in signals
        if signal.action != "buy"
    ]

    if buy_signals:
        buy_codes = {signal.code for signal in buy_signals}
        candidates = snapshot[
            snapshot["code"].isin(buy_codes)
        ].copy()

        accepted, rejected = filter_tradeable_stocks(
            candidates,
            min_listing_days=min_listing_days,
            signal_date=context.signal_date,
        )

        accepted_codes = set(accepted["code"].tolist())

        result.rejected.extend(rejected)

        missing_codes = buy_codes - set(candidates["code"].tolist())
        for code in sorted(missing_codes):
            result.rejected.append({
                "code": code,
                "reasons": ["行情快照中不存在该股票"],
                "checks": {},
            })

        buy_signals = [
            signal for signal in buy_signals
            if signal.code in accepted_codes
        ]

    weights = equal_weight(
        [signal.code for signal in buy_signals],
        max_position=max_position,
        max_single_weight=max_single_weight,
    )

    for signal in buy_signals:
        signal.target_weight = weights.get(signal.code, 0.0)

    result.signals = non_buy_signals + buy_signals
    result.selected_codes = [
        signal.code for signal in buy_signals
    ]

    result.metadata["risk_filter_applied"] = True
    result.metadata["position_method"] = "equal_weight"
    result.metadata["max_position"] = max_position
    result.metadata["max_single_weight"] = max_single_weight

    return result


def run_strategies(
    strategy_names,
    context,
    params_by_strategy=None,
    apply_risk_filter=True,
    min_listing_days=60,
):
    """批量执行多个策略，单个策略失败时保留错误信息。"""
    params_by_strategy = params_by_strategy or {}

    results = {}
    errors = {}

    for name in strategy_names:
        try:
            results[name] = run_strategy(
                name=name,
                context=context,
                params=params_by_strategy.get(name, {}),
                apply_risk_filter=apply_risk_filter,
                min_listing_days=min_listing_days,
            )
        except Exception as exc:
            # Strategy/provider/driver exception text may contain credentials,
            # SQL fragments or private filesystem paths. Keep API-facing
            # batch diagnostics to a stable exception class only.
            errors[name] = {
                "error_type": type(exc).__name__,
            }

    return {
        "signal_date": context.signal_date,
        "execute_date": context.execute_date,
        "results": results,
        "errors": errors,
        "success_count": len(results),
        "failed_count": len(errors),
    }


def summarize_strategy_result(result):
    """将策略结果转成适合 Web 展示的摘要。"""
    if not isinstance(result, StrategyResult):
        raise TypeError("result 必须是 StrategyResult")

    return {
        "strategy_name": result.strategy_name,
        "signal_date": result.signal_date,
        "execute_date": result.execute_date,
        "buy_count": len(result.buy_signals),
        "sell_count": len(result.sell_signals),
        "selected_codes": list(result.selected_codes),
        "rejected_count": len(result.rejected),
        "signals": [
            {
                "code": signal.code,
                "signal_date": signal.signal_date,
                "execute_date": signal.execute_date,
                "action": signal.action,
                "score": signal.score,
                "reason": signal.reason,
                "target_weight": signal.target_weight,
            }
            for signal in result.signals
        ],
    }
