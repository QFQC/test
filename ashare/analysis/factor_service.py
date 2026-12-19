import numpy as np
import pandas as pd

from ashare.analysis.factor_registry import factor_registry

# 导入后自动注册因子
import ashare.analysis.technical_factors  # noqa: F401
import ashare.analysis.fundamental_factors  # noqa: F401
import ashare.analysis.valuation_factors  # noqa: F401

from ashare.analysis.factor_normalizer import (
    cross_sectional_normalize,
    industry_neutralize,
)


SHORT_TERM_WEIGHTS = {
    "momentum_20": 0.20,
    "trend_ma20": 0.20,
    "macd_momentum": 0.15,
    "rsi_6": 0.10,
    "volume_ratio": 0.15,
    "volume_momentum": 0.10,
    "atr_pct": 0.10,
}

MID_TERM_WEIGHTS = {
    "momentum_60": 0.15,
    "trend_ma60": 0.15,
    "momentum_20": 0.10,
    "macd_momentum": 0.10,
    "roe": 0.15,
    "profit_growth": 0.10,
    "revenue_growth": 0.10,
    "market_pe_ttm": 0.075,
    "market_pb_mrq": 0.025,
    "atr_pct": 0.05,
}


def list_factors(category=None):
    return factor_registry.list_factors(category=category)


def get_factor_definitions():
    return {
        name: {
            "name": definition.name,
            "category": definition.category,
            "direction": definition.direction,
            "description": definition.description,
            "requires": list(definition.requires),
        }
        for name, definition in factor_registry.definitions().items()
    }


def _prepare_input(data):
    if not isinstance(data, pd.DataFrame):
        raise TypeError("因子输入必须是 DataFrame")

    if data.empty:
        raise ValueError("因子输入不能为空")

    required = {"code", "trade_date"}
    missing = required - set(data.columns)

    if missing:
        raise ValueError(
            f"因子输入缺少字段：{sorted(missing)}"
        )

    result = data.copy()

    if not result["code"].map(lambda value: isinstance(value, str)).all():
        raise ValueError("code 必须是字符串")
    result["code"] = result["code"].str.strip()
    if result["code"].eq("").any():
        raise ValueError("code 存在空值")

    # Reject numeric values rather than letting pandas interpret them as
    # nanoseconds since the epoch. A factor date must be an explicit calendar
    # date or timestamp supplied by the market-data pipeline.
    raw_dates = result["trade_date"]
    invalid_date_types = raw_dates.map(
        lambda value: isinstance(value, (bool, int, float, np.number))
    )
    if invalid_date_types.any():
        raise ValueError("trade_date 必须是明确的日期或日期时间")

    result["trade_date"] = pd.to_datetime(
        raw_dates, errors="coerce"
    )

    if result["trade_date"].isna().any():
        raise ValueError("trade_date 存在无效日期")

    if result.duplicated(
        subset=["code", "trade_date"]
    ).any():
        raise ValueError("存在重复的 code + trade_date 记录")

    result["_factor_original_order"] = np.arange(len(result))

    return result.sort_values(
        ["code", "trade_date"],
        kind="stable",
    ).reset_index(drop=True)


def _calculate_raw_factor(data, name):
    factor = factor_registry.get(name)
    definition = factor.definition

    missing = set(definition.requires) - set(data.columns)
    if missing:
        raise ValueError(
            f"因子 {name} 缺少字段：{sorted(missing)}"
        )

    values = factor.calculate(data)

    if not isinstance(values, pd.Series):
        raise TypeError(
            f"因子 {name} 必须返回 pandas Series"
        )

    if len(values) != len(data):
        raise ValueError(
            f"因子 {name} 返回数据长度与输入不一致"
        )

    if not values.index.equals(data.index):
        raise ValueError(
            f"因子 {name} 返回索引与输入不一致"
        )

    return pd.to_numeric(
        values, errors="coerce"
    ).replace([np.inf, -np.inf], np.nan)


def calculate_factors(
    data,
    factors,
    normalize=True,
    neutralize=False,
    industry_column="industry",
    winsor_n=3.0,
):
    """
    计算原始因子和标准化因子。

    输出字段：
        factor_name_raw: 原始因子值
        factor_name: 标准化且已处理方向的因子值

    direction=1：数值越高越有利。
    direction=-1：数值越低越有利，标准化后反转方向。
    """
    if isinstance(factors, str):
        factors = [factors]
    else:
        factors = list(factors)

    if not factors:
        raise ValueError("至少指定一个因子")

    if len(set(factors)) != len(factors):
        raise ValueError("因子列表中存在重复名称")

    result = _prepare_input(data)

    definitions = {}

    for name in factors:
        factor = factor_registry.get(name)
        definition = factor.definition
        definitions[name] = definition

        raw_column = f"{name}_raw"
        if raw_column in result.columns or (
            name in result.columns and name not in definition.requires
        ):
            raise ValueError(
                f"输出字段冲突：{name}"
            )

        result[raw_column] = _calculate_raw_factor(
            result, name
        )

    raw_columns = [f"{name}_raw" for name in factors]

    if normalize:
        normalized = cross_sectional_normalize(
            result,
            factor_columns=raw_columns,
            date_column="trade_date",
            method="zscore",
            winsor_n=winsor_n,
        )

        for name in factors:
            direction = definitions[name].direction
            raw_column = f"{name}_raw"
            result[name] = normalized[raw_column] * direction
    else:
        for name in factors:
            direction = definitions[name].direction
            result[name] = (
                result[f"{name}_raw"] * direction
            )

    if neutralize:
        if industry_column not in result.columns:
            raise ValueError(
                f"行业中性化需要字段：{industry_column}"
            )

        result = industry_neutralize(
            result,
            factor_columns=factors,
            industry_column=industry_column,
            date_column="trade_date",
            standardize=True,
            winsor_n=winsor_n,
        )

    result = result.sort_values(
        "_factor_original_order",
        kind="stable",
    ).drop(
        columns=["_factor_original_order"]
    ).reset_index(drop=True)

    return result


def _normalize_weights(weights):
    if not isinstance(weights, dict) or not weights:
        raise ValueError("weights 必须是非空字典")

    normalized = {}

    for name, weight in weights.items():
        factor_registry.get(name)

        if isinstance(weight, (bool, np.bool_)):
            raise ValueError(f"因子 {name} 权重无效")

        try:
            weight = float(weight)
        except (OverflowError, TypeError, ValueError) as exc:
            raise ValueError(f"因子 {name} 权重必须是数值") from exc

        if not np.isfinite(weight) or weight < 0:
            raise ValueError(
                f"因子 {name} 权重必须是有限非负数"
            )

        normalized[name] = weight

    max_weight = max(normalized.values())
    if max_weight <= 0:
        raise ValueError("权重总和必须大于 0")

    # Scale before summing so several individually finite, very large
    # weights cannot overflow the denominator to infinity.
    scaled = {
        name: weight / max_weight
        for name, weight in normalized.items()
    }
    total = sum(scaled.values())

    return {
        name: weight / total
        for name, weight in scaled.items()
    }


def calculate_composite_score(
    data,
    weights=None,
    profile=None,
    neutralize=False,
    industry_column="industry",
):
    """
    计算多因子综合评分。

    profile:
        short_term
        mid_term

    weights:
        自定义权重；传入时优先于 profile。

    缺失因子不填 0。
    每只股票每个交易日只按有效因子的权重重新归一化。
    """
    if weights is None:
        if profile == "short_term":
            weights = SHORT_TERM_WEIGHTS
        elif profile == "mid_term":
            weights = MID_TERM_WEIGHTS
        else:
            raise ValueError(
                "请提供 weights，或指定 short_term / mid_term"
            )

    normalized_weights = _normalize_weights(weights)
    factor_names = list(normalized_weights)

    factor_data = calculate_factors(
        data=data,
        factors=factor_names,
        normalize=True,
        neutralize=neutralize,
        industry_column=industry_column,
    )

    weighted_values = pd.DataFrame(index=factor_data.index)
    available_weights = pd.DataFrame(index=factor_data.index)

    for name, weight in normalized_weights.items():
        values = pd.to_numeric(
            factor_data[name], errors="coerce"
        )

        valid = values.notna()
        weighted_values[name] = values.fillna(0) * weight
        available_weights[name] = valid.astype(float) * weight

    numerator = weighted_values.sum(axis=1)
    denominator = available_weights.sum(axis=1).replace(
        0, np.nan
    )

    factor_data["composite_score"] = (
        numerator / denominator
    )

    factor_data["factor_coverage"] = (
        available_weights.sum(axis=1)
    )

    # Count valid factor observations independently of their configured
    # weights. A valid zero-weight factor is still part of data coverage.
    factor_data["factor_count"] = (
        factor_data[factor_names].notna().sum(axis=1)
    )

    factor_data["score_rank"] = (
        factor_data.groupby("trade_date")[
            "composite_score"
        ].rank(
            ascending=False,
            method="min",
            na_option="bottom",
        )
    )

    return factor_data
