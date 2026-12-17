import numpy as np
import pandas as pd

from ashare.analysis.indicator_service import calculate_indicators
from ashare.strategies.strategy_models import StrategySignal


def prepare_market_data(context):
    """准备截至信号日的行情，统一日期、数值和排序。"""
    data = context.get_market_snapshot()

    required = {
        "code", "trade_date", "open", "high",
        "low", "close", "volume",
    }
    missing = required - set(data.columns)
    if missing:
        raise ValueError(f"策略行情数据缺少字段：{sorted(missing)}")

    data = data.copy()
    data["trade_date"] = pd.to_datetime(
        data["trade_date"], errors="coerce"
    )

    if data["trade_date"].isna().any():
        raise ValueError("策略行情包含无效交易日期")

    data["code"] = data["code"].astype(str).str.strip()
    if data["code"].eq("").any():
        raise ValueError("策略行情包含空股票代码")

    for column in [
        "open", "high", "low", "close", "volume",
        "amount",
    ]:
        if column in data.columns:
            data[column] = pd.to_numeric(
                data[column], errors="coerce"
            )

    data = data.drop_duplicates(
        ["code", "trade_date"], keep="last"
    )

    data = data.sort_values(
        ["code", "trade_date"], kind="stable"
    ).reset_index(drop=True)

    # Keep each symbol's full lookback history only when its latest bar is
    # present on the requested signal date. A suspended/missing/stale symbol
    # must not generate a fresh signal from an older close.
    latest_dates = data.groupby("code")["trade_date"].max()
    fresh_codes = latest_dates[
        latest_dates.dt.date == context.signal_date
    ].index
    data = data[data["code"].isin(fresh_codes)].copy()
    if data.empty:
        raise ValueError(
            "信号日期没有可用的最新交易日行情；拒绝使用过期行情生成策略信号"
        )

    return data.reset_index(drop=True)


def calculate_market_indicators(data, indicators, params=None):
    return calculate_indicators(
        data,
        indicators=indicators,
        params=params or {},
        group_by_code=True,
        sort_by_date=True,
    )


def latest_rows(data):
    """取每只股票截至信号日的最新行情。"""
    return (
        data.sort_values(
            ["code", "trade_date"], kind="stable"
        )
        .groupby("code", sort=False)
        .tail(1)
        .copy()
    )


def finite_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None

    if not np.isfinite(number):
        return None

    return number


def make_buy_signal(
    context,
    code,
    score,
    reason,
    metadata=None,
):
    score = finite_number(score)
    if score is None:
        raise ValueError(f"{code} 信号评分不是有效数值")

    return StrategySignal(
        code=str(code),
        signal_date=context.signal_date,
        execute_date=context.execute_date,
        action="buy",
        score=score,
        reason=reason,
        metadata=metadata or {},
    )


def get_factor_snapshot(context):
    data = context.get_factor_snapshot()

    if data.empty:
        raise ValueError(
            "当前信号日期没有因子截面数据，请先准备 factor_data"
        )

    if "code" not in data.columns:
        raise ValueError("因子数据缺少 code 字段")

    data = data.copy()
    data["code"] = data["code"].astype(str).str.strip()

    if data["code"].duplicated().any():
        raise ValueError("因子截面存在重复股票代码")

    return data


def select_top_signals(
    context,
    candidates,
    top_n,
    min_score=None,
):
    if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n <= 0:
        raise ValueError("top_n 必须是正整数")

    if min_score is not None:
        candidates = [
            item for item in candidates
            if item.score >= float(min_score)
        ]

    candidates.sort(
        key=lambda item: item.score,
        reverse=True,
    )

    return candidates[:top_n]
