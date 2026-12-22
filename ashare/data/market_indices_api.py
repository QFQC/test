"""Authenticated market-index overview backed only by quality-approved persisted bars."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import and_

from ashare.database import DataQuality, DailyBar, SessionLocal


# Explicitly scoped benchmark universe; no fuzzy code/name matching.
INDEX_UNIVERSE = (
    ("sh000001", "上证指数", "SSE Composite"),
    ("sz399001", "深证成指", "SZSE Component"),
    ("sz399006", "创业板指", "ChiNext"),
)


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/market/indices", tags=["market"])
    def market_indices(user: dict = Depends(current_user_dependency)):
        session = SessionLocal()
        try:
            items = []
            for code, name, english_name in INDEX_UNIVERSE:
                bar = (
                    session.query(DailyBar)
                    .filter(
                        DailyBar.code == code,
                        DailyBar.adjust_type == "none",
                    )
                    .order_by(DailyBar.trade_date.desc(), DailyBar.id.desc())
                    .first()
                )
                if bar is None:
                    items.append({
                        "code": code, "name": name, "english_name": english_name,
                        "status": "unavailable", "reason": "missing_daily_bar",
                    })
                    continue

                quality_rows = (
                    session.query(DataQuality)
                    .filter(
                        DataQuality.code == code,
                        DataQuality.trade_date == bar.trade_date,
                        DataQuality.source == bar.source,
                        DataQuality.adjust_type == "none",
                    )
                    .order_by(DataQuality.checked_at.desc(), DataQuality.id.desc())
                    .all()
                )
                quality_ok = (
                    bar.quality_status == "passed"
                    and bool(quality_rows)
                    and all(row.quality_status == "passed" for row in quality_rows)
                )
                if not quality_ok:
                    items.append({
                        "code": code, "name": name, "english_name": english_name,
                        "status": "unverified", "trade_date": bar.trade_date.isoformat(),
                        "source": bar.source,
                        "reason": "quality_missing_or_failed",
                    })
                    continue

                pct_change = bar.pct_chg
                if (
                    pct_change is None
                    and bar.preclose is not None
                    and bar.preclose > 0
                    and bar.close is not None
                    and bar.close > 0
                ):
                    pct_change = (bar.close / bar.preclose - 1.0) * 100.0
                items.append({
                    "code": code, "name": name, "english_name": english_name,
                    "status": "available", "trade_date": bar.trade_date.isoformat(),
                    "source": bar.source, "adjust_type": bar.adjust_type,
                    "open": bar.open, "high": bar.high, "low": bar.low,
                    "close": bar.close, "volume": bar.volume, "amount": bar.amount,
                    "pct_change": pct_change, "quality_status": "passed",
                })

            available_dates = [item["trade_date"] for item in items if item.get("trade_date")]
            return {
                "items": items,
                "as_of": max(available_dates) if available_dates else None,
                "available_count": sum(item["status"] == "available" for item in items),
                "unavailable_count": sum(item["status"] != "available" for item in items),
                "note": "仅返回持久化的不复权指数日线；缺失或质量未通过的数据不会被补造。",
            }
        finally:
            session.close()

    return router
