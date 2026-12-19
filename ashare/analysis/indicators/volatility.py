import math
from numbers import Real

import numpy as np
import pandas as pd

from ashare.analysis.indicator_base import (
    validate_ohlcv,
    validate_period,
)
from ashare.analysis.indicator_registry import register_indicator


@register_indicator("bollinger", aliases=["boll", "bbands"])
def calculate_bollinger(
    data,
    period=20,
    num_std=2.0,
):
    """布林带指标。"""
    df = validate_ohlcv(data)

    period = validate_period(period)

    if (
        isinstance(num_std, (bool, np.bool_))
        or not isinstance(num_std, Real)
        or not math.isfinite(float(num_std))
        or num_std <= 0
    ):
        raise ValueError("num_std 必须是有限正数")
    num_std = float(num_std)

    middle = df["close"].rolling(
        window=period,
        min_periods=period,
    ).mean()

    std = df["close"].rolling(
        window=period,
        min_periods=period,
    ).std(ddof=0)

    upper = middle + num_std * std
    lower = middle - num_std * std

    width = (upper - lower) / middle.where(middle != 0)
    percent_b = (
        (df["close"] - lower)
        / (upper - lower).where((upper - lower) != 0)
    )

    return pd.DataFrame(
        {
            "boll_upper": upper,
            "boll_middle": middle,
            "boll_lower": lower,
            "boll_width": width,
            "boll_percent_b": percent_b,
        },
        index=df.index,
    )


@register_indicator("atr")
def calculate_atr(data, period=14):
    """ATR 平均真实波幅，采用 Wilder 平滑。"""
    df = validate_ohlcv(data)

    period = validate_period(period)

    previous_close = df["close"].shift(1)

    true_range = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - previous_close).abs(),
            (df["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    atr = true_range.ewm(
        alpha=1 / period,
        adjust=False,
        min_periods=period,
    ).mean()

    return pd.DataFrame(
        {"atr": atr},
        index=df.index,
    )
