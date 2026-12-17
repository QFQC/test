from abc import ABC, abstractmethod

import numpy as np
import pandas as pd


REQUIRED_PRICE_COLUMNS = [
    "open", "high", "low", "close", "volume",
]


def validate_ohlcv(data):
    if not isinstance(data, pd.DataFrame):
        raise TypeError("行情数据必须是 pandas DataFrame")

    missing = [
        column for column in REQUIRED_PRICE_COLUMNS
        if column not in data.columns
    ]
    if missing:
        raise ValueError(f"行情数据缺少必要字段：{missing}")

    if data.empty:
        raise ValueError("行情数据不能为空")

    result = data.copy()

    for column in REQUIRED_PRICE_COLUMNS:
        result[column] = pd.to_numeric(
            result[column], errors="coerce"
        )

    return result


def validate_period(period, name="period"):
    if isinstance(period, bool) or not isinstance(period, int):
        raise ValueError(f"{name} 必须是正整数")
    if period <= 0:
        raise ValueError(f"{name} 必须大于 0")
    return period


def safe_divide(numerator, denominator):
    """
    安全除法。
    分母为 0 或无效值时返回 NaN。
    """
    numerator = pd.Series(numerator)
    denominator = pd.Series(denominator)

    denominator = denominator.where(
        denominator.notna() & (denominator != 0)
    )

    result = numerator / denominator
    return result.replace([np.inf, -np.inf], np.nan)


class Indicator(ABC):
    """技术指标统一接口。"""

    name = None
    description = ""

    @abstractmethod
    def calculate(self, data, **params):
        raise NotImplementedError

    def __call__(self, data, **params):
        return self.calculate(data, **params)
