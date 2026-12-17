import numpy as np
import pandas as pd

from ashare.analysis.factor_registry import register_factor
from ashare.analysis.indicator_service import calculate_indicators


def _calculate_indicators(data, indicators, params=None):
    return calculate_indicators(
        data,
        indicators=indicators,
        params=params or {},
        group_by_code=("code" in data.columns),
        sort_by_date=("trade_date" in data.columns),
    )


@register_factor(
    "momentum_20",
    category="momentum",
    direction=1,
    description="20个交易日价格动量",
    requires=("close",),
)
def momentum_20(data):
    df = data.copy()
    close = pd.to_numeric(df["close"], errors="coerce")

    if "code" in df.columns:
        result = close.groupby(df["code"], sort=False).pct_change(20)
    else:
        result = close.pct_change(20)

    return result.rename("momentum_20")


@register_factor(
    "momentum_60",
    category="momentum",
    direction=1,
    description="60个交易日价格动量",
    requires=("close",),
)
def momentum_60(data):
    df = data.copy()
    close = pd.to_numeric(df["close"], errors="coerce")

    if "code" in df.columns:
        result = close.groupby(df["code"], sort=False).pct_change(60)
    else:
        result = close.pct_change(60)

    return result.rename("momentum_60")


@register_factor(
    "trend_ma20",
    category="trend",
    direction=1,
    description="收盘价相对20日均线的偏离程度",
    requires=("close",),
)
def trend_ma20(data):
    calculated = _calculate_indicators(
        data,
        ["ma"],
        {"ma": {"periods": (20,)}},
    )

    result = (
        calculated["close"] / calculated["ma_20"] - 1
    )
    return result.rename("trend_ma20")


@register_factor(
    "trend_ma60",
    category="trend",
    direction=1,
    description="收盘价相对60日均线的偏离程度",
    requires=("close",),
)
def trend_ma60(data):
    calculated = _calculate_indicators(
        data,
        ["ma"],
        {"ma": {"periods": (60,)}},
    )

    result = (
        calculated["close"] / calculated["ma_60"] - 1
    )
    return result.rename("trend_ma60")


@register_factor(
    "macd_momentum",
    category="momentum",
    direction=1,
    description="MACD 柱线相对收盘价的强度",
    requires=("close",),
)
def macd_momentum(data):
    calculated = _calculate_indicators(data, ["macd"])

    result = (
        calculated["macd"] /
        calculated["close"].replace(0, np.nan)
    )
    return result.rename("macd_momentum")


@register_factor(
    "rsi_6",
    category="momentum",
    direction=1,
    description="6周期 RSI 强弱指标",
    requires=("close",),
)
def rsi_6(data):
    calculated = _calculate_indicators(
        data,
        ["rsi"],
        {"rsi": {"periods": (6,)}},
    )
    return calculated["rsi_6"].rename("rsi_6")


@register_factor(
    "atr_pct",
    category="volatility",
    direction=-1,
    description="ATR占收盘价比例，低波动方向为正",
    requires=("high", "low", "close"),
)
def atr_pct(data):
    calculated = _calculate_indicators(
        data,
        ["atr"],
        {"atr": {"period": 14}},
    )

    result = (
        calculated["atr"] /
        calculated["close"].replace(0, np.nan)
    )
    return result.rename("atr_pct")


@register_factor(
    "boll_width",
    category="volatility",
    direction=-1,
    description="布林带宽度，较低值代表波动收敛",
    requires=("close",),
)
def boll_width(data):
    calculated = _calculate_indicators(
        data,
        ["bollinger"],
        {"bollinger": {"period": 20, "num_std": 2}},
    )
    return calculated["boll_width"].rename("boll_width")


@register_factor(
    "volume_ratio",
    category="volume",
    direction=1,
    description="近期成交量相对均量的比例",
    requires=("volume",),
)
def volume_ratio(data):
    calculated = _calculate_indicators(
        data,
        ["volume_ratio"],
        {"volume_ratio": {"period": 5}},
    )
    return calculated["volume_ratio_5"].rename("volume_ratio")


@register_factor(
    "volume_momentum",
    category="volume",
    direction=1,
    description="成交量相对20日均量的偏离程度",
    requires=("volume",),
)
def volume_momentum(data):
    df = data.copy()
    volume = pd.to_numeric(df["volume"], errors="coerce")

    if "code" in df.columns:
        average = volume.groupby(
            df["code"], sort=False
        ).transform(
            lambda series: series.rolling(
                20, min_periods=20
            ).mean()
        )
    else:
        average = volume.rolling(
            20, min_periods=20
        ).mean()

    result = volume / average.replace(0, np.nan)
    return result.rename("volume_momentum")
