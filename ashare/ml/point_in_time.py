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
PIT_SNAPSHOT_MARKER = "_pit_fundamental_snapshot_available"


def attach_point_in_time_fundamentals(
    bars: pd.DataFrame,
    snapshots: pd.DataFrame,
) -> pd.DataFrame:
    """Attach the latest strictly earlier, non-empty announcement snapshot.

    Exact same-day matches are excluded because a date-only announcement field
    cannot prove that the report was public before the market close. The marker
    records row-level evidence; callers must not infer PIT coverage from the
    presence of a financial column somewhere in the whole frame.
    """
    if bars.empty:
        result = bars.copy()
        result[PIT_SNAPSHOT_MARKER] = pd.Series(False, index=result.index, dtype=bool)
        return result

    required_bars = {"code", "trade_date"}
    if missing := required_bars - set(bars.columns):
        raise ValueError(f"行情缺少字段：{sorted(missing)}")

    if snapshots.empty:
        result = bars.copy()
        result[PIT_SNAPSHOT_MARKER] = pd.Series(False, index=result.index, dtype=bool)
        return result

    required_snapshots = {"code", "ann_date", "report_period", *FINANCIAL_FIELDS}
    if missing := required_snapshots - set(snapshots.columns):
        raise ValueError(f"财务快照缺少字段：{sorted(missing)}")

    left = bars.copy()
    right = snapshots.copy()
    left["code"] = left["code"].astype(str)
    right["code"] = right["code"].astype(str)
    left["trade_date"] = pd.to_datetime(left["trade_date"], errors="coerce")
    right["ann_date"] = pd.to_datetime(right["ann_date"], errors="coerce")
    right["report_period"] = pd.to_datetime(right["report_period"], errors="coerce")
    if (left["trade_date"].isna().any() or right["ann_date"].isna().any()
            or right["report_period"].isna().any()):
        raise ValueError("行情日期、财报公告日期或报告期无效")
    right = right.dropna(subset=["code", "ann_date", "report_period"])
    # A date-only announcement is available from the next calendar day.
    # The report period itself must not be later than the signal date.
    right["_pit_available_date"] = pd.concat([
        right["ann_date"] + pd.Timedelta(days=1),
        right["report_period"],
    ], axis=1).max(axis=1)
    right = right.sort_values(
        ["_pit_available_date", "code", "ann_date", "report_period"],
        kind="stable",
    ).drop_duplicates(["code", "_pit_available_date"], keep="last")

    if right.empty:
        result = left.copy()
        result[PIT_SNAPSHOT_MARKER] = False
        return result.reset_index(drop=True)

    merged = pd.merge_asof(
        left.sort_values(["trade_date", "code"], kind="stable"),
        right.sort_values(["_pit_available_date", "code"], kind="stable"),
        left_on="trade_date",
        right_on="_pit_available_date",
        by="code",
        direction="backward",
        allow_exact_matches=True,
    )
    has_announcement = (
        merged["ann_date"].notna()
        & (merged["ann_date"] < merged["trade_date"])
    )
    report_period_available = merged["report_period"].notna() & (
        merged["report_period"] <= merged["trade_date"]
    )
    has_fundamental_values = merged[list(FINANCIAL_FIELDS)].notna().any(axis=1)
    merged[PIT_SNAPSHOT_MARKER] = (
        has_announcement & report_period_available & has_fundamental_values
    ).astype(bool)
    return merged.drop(columns=["_pit_available_date"], errors="ignore").reset_index(drop=True)
