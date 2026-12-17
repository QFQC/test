import pandas as pd

from ashare.analysis.indicator_base import (
    validate_ohlcv,
    validate_period,
)
from ashare.analysis.indicator_registry import register_indicator


@register_indicator("volume")
def calculate_volume(data, periods=(5, 10, 20)):
    """成交量移动平均线。"""
    df = validate_ohlcv(data)
    result = pd.DataFrame(index=df.index)

    for period in periods:
        period = validate_period(period)

        result[f"volume_ma_{period}"] = df["volume"].rolling(
            window=period,
            min_periods=period,
        ).mean()

    return result


@register_indicator("volume_ratio")
def calculate_volume_ratio(data, period=5):
    """
    量比的简化历史版本：
    当日成交量 / 最近 period 个交易日（包含当日）的平均成交量。
    """
    df = validate_ohlcv(data)
    period = validate_period(period)

    average = df["volume"].rolling(
        window=period,
        min_periods=period,
    ).mean()

    ratio = df["volume"] / average.where(average != 0)

    return pd.DataFrame(
        {f"volume_ratio_{period}": ratio},
        index=df.index,
    )


@register_indicator("obv")
def calculate_obv(data):
    """能量潮 OBV。"""
    df = validate_ohlcv(data)

    direction = df["close"].diff().map(
        lambda value: 1 if value > 0
        else (-1 if value < 0 else 0)
    )

    obv = (direction * df["volume"]).fillna(0).cumsum()

    return pd.DataFrame(
        {"obv": obv},
        index=df.index,
    )
