import pandas as pd

from ashare.analysis.indicator_base import validate_ohlcv
from ashare.analysis.indicator_registry import indicator_registry

# 导入模块时自动完成指标注册
import ashare.analysis.indicators  # noqa: F401


DEFAULT_INDICATORS = [
    "ma",
    "ema",
    "macd",
    "rsi",
    "cci",
    "kdj",
    "bollinger",
    "atr",
    "volume",
    "volume_ratio",
    "obv",
]


def list_indicators():
    """获取已注册指标及别名。"""
    return indicator_registry.list_indicators()


def calculate_indicator(
    data,
    name,
    **params,
):
    """计算单个指标，返回指标结果 DataFrame。"""
    df = validate_ohlcv(data)

    result = indicator_registry.calculate(
        name,
        df,
        **params,
    )

    if not isinstance(result, pd.DataFrame):
        raise TypeError(
            f"指标 {name} 必须返回 pandas DataFrame"
        )

    if not result.index.equals(df.index):
        raise ValueError(
            f"指标 {name} 返回结果的索引必须与输入数据一致"
        )

    if result.columns.duplicated().any():
        raise ValueError(
            f"指标 {name} 返回了重复字段"
        )

    return result


def _calculate_one_group(
    group,
    indicators,
    params,
):
    result = group.copy()

    for name in indicators:
        indicator_params = params.get(name, {})

        if not isinstance(indicator_params, dict):
            raise TypeError(
                f"指标 {name} 的参数必须是 dict"
            )

        calculated = calculate_indicator(
            group,
            name,
            **indicator_params,
        )

        duplicated = set(result.columns) & set(calculated.columns)
        if duplicated:
            raise ValueError(
                f"指标 {name} 输出字段与行情字段或其他指标冲突："
                f"{sorted(duplicated)}"
            )

        result = pd.concat(
            [result, calculated],
            axis=1,
        )

    return result


def calculate_indicators(
    data,
    indicators=None,
    params=None,
    group_by_code=True,
    sort_by_date=True,
):
    """
    统一计算多个技术指标。

    参数：
        data:
            日线行情 DataFrame。
        indicators:
            指标名称列表，默认计算全部基础指标。
        params:
            指标参数字典，例如：
            {
                "ma": {"periods": (5, 10, 20)},
                "macd": {"fast": 12, "slow": 26, "signal": 9},
                "rsi": {"periods": (6, 12, 24)},
                "kdj": {"period": 9},
                "atr": {"period": 14},
            }
        group_by_code:
            True 时按股票代码独立计算，防止跨股票污染。
        sort_by_date:
            True 时按交易日期升序计算。

    返回：
        包含原始行情字段及指标字段的 DataFrame。
        保持输入数据的原始行顺序。
    """
    df = validate_ohlcv(data)

    if indicators is None:
        indicators = list(DEFAULT_INDICATORS)
    elif isinstance(indicators, str):
        indicators = [indicators]
    else:
        indicators = list(indicators)

    if not indicators:
        raise ValueError("至少指定一个技术指标")

    if len(set(indicators)) != len(indicators):
        raise ValueError("指标列表中存在重复指标")

    params = params or {}
    if not isinstance(params, dict):
        raise TypeError("params 必须是 dict")

    for name in indicators:
        if not indicator_registry.contains(name):
            raise KeyError(f"未注册的技术指标：{name}")

    if "_indicator_row_order" in df.columns:
        raise ValueError("行情数据包含保留字段 _indicator_row_order")

    if sort_by_date and "trade_date" not in df.columns:
        raise ValueError("按日期排序时必须包含 trade_date 字段")

    if group_by_code and "code" not in df.columns:
        raise ValueError("按股票分组计算时必须包含 code 字段")

    work = df.copy().reset_index(drop=True)
    work["_indicator_row_order"] = range(len(work))

    if sort_by_date:
        work["_indicator_sort_date"] = pd.to_datetime(
            work["trade_date"],
            errors="coerce",
        )

        if work["_indicator_sort_date"].isna().any():
            raise ValueError("trade_date 存在无法识别的日期")

        work = work.sort_values(
            ["_indicator_sort_date"],
            kind="stable",
        )

    if group_by_code:
        if work["code"].isna().any():
            raise ValueError("code 存在空值")

        groups = work.groupby(
            "code",
            sort=False,
            group_keys=False,
        )
    else:
        groups = [(None, work)]

    outputs = []

    for _, group in groups:
        group = group.copy()

        if sort_by_date:
            group = group.sort_values(
                "_indicator_sort_date",
                kind="stable",
            )

        calculated = _calculate_one_group(
            group=group,
            indicators=indicators,
            params=params,
        )
        outputs.append(calculated)

    if not outputs:
        return df.copy()

    result = pd.concat(outputs, axis=0)

    result = result.sort_values(
        "_indicator_row_order",
        kind="stable",
    )

    result = result.drop(
        columns=[
            "_indicator_row_order",
            "_indicator_sort_date",
        ],
        errors="ignore",
    )

    return result.reset_index(drop=True)
