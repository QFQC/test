import numpy as np
import pandas as pd

from ashare.analysis.indicator_base import (
    validate_ohlcv,
    validate_period,
)
from ashare.analysis.indicator_registry import register_indicator


@register_indicator("rsi")
def calculate_rsi(data, periods=(6, 12, 24)):
    """
    RSI 相对强弱指标。
    使用 Wilder 平滑方式。
    """
    df = validate_ohlcv(data)
    result = pd.DataFrame(index=df.index)

    delta = df["close"].diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    for period in periods:
        period = validate_period(period)

        avg_gain = gain.ewm(
            alpha=1 / period,
            adjust=False,
            min_periods=period,
        ).mean()

        avg_loss = loss.ewm(
            alpha=1 / period,
            adjust=False,
            min_periods=period,
        ).mean()

        rs = avg_gain / avg_loss.replace(0, np.nan)
        rsi = 100 - (100 / (1 + rs))

        # 只有上涨、没有下跌时 RSI 为 100；
        # 涨跌均为 0 时 RSI 定义为 50。
        rsi = rsi.mask(
            (avg_loss == 0) & (avg_gain > 0),
            100,
        )
        rsi = rsi.mask(
            (avg_loss == 0) & (avg_gain == 0),
            50,
        )

        result[f"rsi_{period}"] = rsi

    return result


@register_indicator("kdj")
def calculate_kdj(
    data,
    period=9,
    k_period=3,
    d_period=3,
):
    """KDJ 随机指标。"""
    df = validate_ohlcv(data)

    period = validate_period(period)
    k_period = validate_period(k_period, "k_period")
    d_period = validate_period(d_period, "d_period")

    lowest = df["low"].rolling(
        window=period,
        min_periods=period,
    ).min()

    highest = df["high"].rolling(
        window=period,
        min_periods=period,
    ).max()

    denominator = (highest - lowest).replace(0, np.nan)
    rsv = (df["close"] - lowest) / denominator * 100

    # 常见平滑定义：K、D 采用 1/3 递推平滑。
    k = rsv.ewm(
        alpha=1 / k_period,
        adjust=False,
        min_periods=1,
    ).mean()

    d = k.ewm(
        alpha=1 / d_period,
        adjust=False,
        min_periods=1,
    ).mean()

    j = 3 * k - 2 * d

    return pd.DataFrame(
        {
            "kdj_rsv": rsv,
            "kdj_k": k,
            "kdj_d": d,
            "kdj_j": j,
        },
        index=df.index,
    )



@register_indicator("cci")
def calculate_cci(data, period=20, constant=0.015):
    """商品通道指数 CCI；使用典型价格及滚动平均绝对偏差。"""
    df = validate_ohlcv(data)
    period = validate_period(period)
    if not np.isfinite(float(constant)) or float(constant) <= 0:
        raise ValueError("constant 必须是有限正数")
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    average = typical.rolling(window=period, min_periods=period).mean()
    mean_deviation = typical.rolling(window=period, min_periods=period).apply(
        lambda values: float(np.mean(np.abs(values - np.mean(values)))),
        raw=True,
    )
    cci = (typical - average) / (float(constant) * mean_deviation.replace(0, np.nan))
    return pd.DataFrame({f"cci_{period}": cci}, index=df.index)
