"""Persist Baostock point-in-time daily valuation snapshots."""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from ashare.data.storage import upsert_daily_bars


VALUATION_COLUMNS = (
    "pe_ttm",
    "pb_mrq",
    "ps_ttm",
    "pcf_ncf_ttm",
    "is_st",
)


def sync_daily_valuation_snapshot(
    snapshot: pd.DataFrame,
    trade_date: date | str,
    *,
    session=None,
) -> dict:
    """Validate and upsert one all-market unadjusted snapshot.

    The snapshot is stored with adjust_type='none'. Adjusted price histories
    can then join the same code/date valuation fields without mixing adjusted
    prices with point-in-time valuation ratios.
    """
    if isinstance(trade_date, datetime):
        expected_date = trade_date.date()
    elif isinstance(trade_date, date):
        expected_date = trade_date
    else:
        expected_date = date.fromisoformat(str(trade_date).strip())

    if not isinstance(snapshot, pd.DataFrame):
        raise TypeError("snapshot 必须是 pandas DataFrame")
    if snapshot.empty:
        raise ValueError("Baostock 全市场估值快照为空，拒绝写入")

    required = {
        "code", "trade_date", "open", "high", "low", "close",
        "volume", "amount", "source", "adjust_type",
        *VALUATION_COLUMNS,
    }
    missing = sorted(required - set(snapshot.columns))
    if missing:
        raise ValueError(f"估值快照缺少必要字段：{missing}")

    data = snapshot.copy()
    from ashare.data.stock_service import normalize_stock_code

    data["code"] = data["code"].map(normalize_stock_code)
    data["trade_date"] = pd.to_datetime(
        data["trade_date"], errors="coerce"
    ).dt.date
    if data["trade_date"].isna().any():
        raise ValueError("估值快照包含无效交易日期")
    if (data["trade_date"] != expected_date).any():
        raise ValueError("估值快照包含与请求日期不一致的记录")
    # Validate the full row identity before duplicate detection so a duplicate
    # code cannot mask a null or mixed provider/adjustment identity.
    if data["source"].isna().any() or not data["source"].eq("baostock").all():
        raise ValueError("估值快照每条记录的数据源都必须为 baostock")
    if data["adjust_type"].isna().any() or not data["adjust_type"].eq("none").all():
        raise ValueError("估值快照每条记录的价格口径都必须为 none")
    if data["code"].duplicated().any():
        raise ValueError("估值快照包含重复股票代码")
    if not data[list(VALUATION_COLUMNS[:4])].notna().any().any():
        raise ValueError("估值快照没有任何可用估值指标，拒绝标记为已采集")

    return upsert_daily_bars(data, session=session)
