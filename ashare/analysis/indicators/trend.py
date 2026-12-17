import pandas as pd

from ashare.analysis.indicator_base import (
    validate_ohlcv,
    validate_period,
)
from ashare.analysis.indicator_registry import register_indicator


@register_indicator("ma", aliases=["sma"])
def calculate_ma(data, periods=(5, 10, 20, 60)):
    """简单移动平均线。"""
    df = validate_ohlcv(data)
    result = pd.DataFrame(index=df.index)

    for period in periods:
        period = validate_period(period)
        result[f"ma_{period}"] = df["close"].rolling(
            window=period,
            min_periods=period,
        ).mean()

    return result


@register_indicator("ema")
def calculate_ema(data, periods=(5, 10, 20, 60)):
    """指数移动平均线。"""
    df = validate_ohlcv(data)
    result = pd.DataFrame(index=df.index)

    for period in periods:
        period = validate_period(period)
        result[f"ema_{period}"] = df["close"].ewm(
            span=period,
            adjust=False,
            min_periods=period,
        ).mean()

    return result


@register_indicator("macd")
def calculate_macd(
    data,
    fast=12,
    slow=26,
    signal=9,
):
    """MACD 指标。"""
    df = validate_ohlcv(data)

    fast = validate_period(fast, "fast")
    slow = validate_period(slow, "slow")
    signal = validate_period(signal, "signal")

    if fast >= slow:
        raise ValueError("MACD fast 必须小于 slow")

    ema_fast = df["close"].ewm(
        span=fast,
        adjust=False,
        min_periods=fast,
    ).mean()

    ema_slow = df["close"].ewm(
        span=slow,
        adjust=False,
        min_periods=slow,
    ).mean()

    dif = ema_fast - ema_slow

    dea = dif.ewm(
        span=signal,
        adjust=False,
        min_periods=signal,
    ).mean()

    macd = (dif - dea) * 2

    return pd.DataFrame(
        {
            "macd_dif": dif,
            "macd_dea": dea,
            "macd": macd,
        },
        index=df.index,
    )
