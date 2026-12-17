"""Point-in-time market valuation factors from daily Baostock snapshots."""
from __future__ import annotations

import pandas as pd

from ashare.analysis.factor_registry import register_factor


def _positive_ratio(data: pd.DataFrame, column: str) -> pd.Series:
    values = pd.to_numeric(data[column], errors="coerce")
    return values.where(values > 0).rename(column)


@register_factor(
    "market_pe_ttm",
    category="valuation",
    direction=-1,
    description="交易日快照滚动市盈率 TTM，较低估值方向为正",
    requires=("pe_ttm",),
)
def market_pe_ttm(data):
    return _positive_ratio(data, "pe_ttm")


@register_factor(
    "market_pb_mrq",
    category="valuation",
    direction=-1,
    description="交易日快照市净率 MRQ，较低估值方向为正",
    requires=("pb_mrq",),
)
def market_pb_mrq(data):
    return _positive_ratio(data, "pb_mrq")


@register_factor(
    "market_ps_ttm",
    category="valuation",
    direction=-1,
    description="交易日快照滚动市销率 TTM，较低估值方向为正",
    requires=("ps_ttm",),
)
def market_ps_ttm(data):
    return _positive_ratio(data, "ps_ttm")


@register_factor(
    "market_pcf_ncf_ttm",
    category="valuation",
    direction=-1,
    description="交易日快照滚动市现率 TTM，较低估值方向为正",
    requires=("pcf_ncf_ttm",),
)
def market_pcf_ncf_ttm(data):
    return _positive_ratio(data, "pcf_ncf_ttm")


@register_factor(
    "market_is_st",
    category="risk",
    direction=-1,
    description="交易日历史 ST 标记，ST 股票得分方向为负",
    requires=("is_st",),
)
def market_is_st(data):
    values = pd.to_numeric(data["is_st"], errors="coerce")
    return values.where(values.isin([0, 1])).rename("is_st")
