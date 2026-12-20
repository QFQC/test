"""Point-in-time joins for financial statements and daily market observations."""
from __future__ import annotations

import pandas as pd


FINANCIAL_FIELDS = (
    "roe",
    "debt_to_assets",
    "revenue_growth",
    "profit_growth",
    "gross_margin",
    "current_ratio",
    "quick_ratio",
    "operating_cashflow_to_revenue",
    "eps",
    "bps",
)


def attach_point_in_time_fundamentals(
    bars: pd.DataFrame,
    snapshots: pd.DataFrame,
) -> pd.DataFrame:
    """Attach the latest strictly earlier announcement to each daily bar.

    Exact same-day matches are excluded because a date-only announcement field
    cannot prove that the report was public before the market close.
    """
    if bars.empty or snapshots.empty:
        return bars.copy()
    required_bars = {"code", "trade_date"}
    required_snapshots = {"code", "ann_date", *FINANCIAL_FIELDS}
    if missing := required_bars - set(bars.columns):
        raise ValueError(f"行情缺少字段：{sorted(missing)}")
    if missing := required_snapshots - set(snapshots.columns):
        raise ValueError(f"财务快照缺少字段：{sorted(missing)}")

    left = bars.copy()
    right = snapshots.copy()
    left["code"] = left["code"].astype(str)
    right["code"] = right["code"].astype(str)
    left["trade_date"] = pd.to_datetime(left["trade_date"], errors="coerce")
    right["ann_date"] = pd.to_datetime(right["ann_date"], errors="coerce")
    if left["trade_date"].isna().any() or right["ann_date"].isna().any():
        raise ValueError("行情日期或财报公告日期无效")
    right = right.dropna(subset=["code", "ann_date"])
    right = right.sort_values(
        ["ann_date", "code", "report_period"] if "report_period" in right.columns
        else ["ann_date", "code"],
        kind="stable",
    ).drop_duplicates(["code", "ann_date"], keep="last")
    merged = pd.merge_asof(
        left.sort_values(["trade_date", "code"], kind="stable"),
        right.sort_values(["ann_date", "code"], kind="stable"),
        left_on="trade_date",
        right_on="ann_date",
        by="code",
        direction="backward",
        allow_exact_matches=False,
    )
    return merged.drop(columns=["ann_date"], errors="ignore").reset_index(drop=True)
