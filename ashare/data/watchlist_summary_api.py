"""Owner-scoped watchlist summary using only quality-approved persisted bars."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from ashare.database import DataQuality, DailyBar, SessionLocal, Stock


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/watchlists/{watchlist_id}/summary", tags=["watchlists"])
    def watchlist_summary(watchlist_id: int, user: dict = Depends(current_user_dependency)):
        session = SessionLocal()
        try:
            owned = session.execute(text("""
                SELECT id, name FROM user_watchlists
                WHERE id=:watchlist_id AND user_id=:user_id
            """), {"watchlist_id": watchlist_id, "user_id": user["id"]}).mappings().first()
            if owned is None:
                raise HTTPException(status_code=404, detail="自选股列表不存在")

            rows = session.execute(text("""
                SELECT s.stock_code AS code, st.name
                FROM user_watchlist_stocks s
                LEFT JOIN stocks st ON st.code=s.stock_code
                WHERE s.watchlist_id=:watchlist_id
                ORDER BY s.stock_code
            """), {"watchlist_id": watchlist_id}).mappings().all()

            items = []
            counts = {"available": 0, "unverified": 0, "missing": 0,
                      "advancing": 0, "declining": 0, "unchanged": 0}
            dates = []
            for row in rows:
                code = row["code"]
                bar = (
                    session.query(DailyBar)
                    .filter(DailyBar.code == code, DailyBar.adjust_type == "none")
                    .order_by(DailyBar.trade_date.desc(), DailyBar.id.desc())
                    .first()
                )
                if bar is None:
                    counts["missing"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "missing", "reason": "missing_unadjusted_bar"})
                    continue
                quality_rows = session.query(DataQuality).filter(
                    DataQuality.code == code,
                    DataQuality.trade_date == bar.trade_date,
                    DataQuality.source == bar.source,
                    DataQuality.adjust_type == "none",
                ).all()
                if (bar.quality_status != "passed" or not quality_rows
                        or any(q.quality_status != "passed" for q in quality_rows)):
                    counts["unverified"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "unverified",
                                  "trade_date": bar.trade_date.isoformat(),
                                  "reason": "quality_missing_or_failed"})
                    continue
                pct = bar.pct_chg
                if pct is None:
                    if bar.preclose is None or bar.preclose <= 0:
                        counts["unverified"] += 1
                        items.append({"code": code, "name": row["name"],
                                      "status": "unverified",
                                      "trade_date": bar.trade_date.isoformat(),
                                      "reason": "missing_valid_preclose"})
                        continue
                    pct = (bar.close / bar.preclose - 1.0) * 100.0
                counts["available"] += 1
                dates.append(bar.trade_date)
                if pct > 0:
                    counts["advancing"] += 1
                elif pct < 0:
                    counts["declining"] += 1
                else:
                    counts["unchanged"] += 1
                items.append({
                    "code": code, "name": row["name"], "status": "available",
                    "trade_date": bar.trade_date.isoformat(), "source": bar.source,
                    "close": bar.close, "pct_change": pct,
                })

            return {
                "watchlist": {"id": owned["id"], "name": owned["name"]},
                "summary": {
                    "total": len(rows), **counts,
                    "coverage_ratio": counts["available"] / len(rows) if rows else None,
                    "latest_trade_date": max(dates).isoformat() if dates else None,
                },
                "items": items,
                "note": "只读取当前用户拥有的自选列表；行情仅采用不复权日线且所有匹配质量记录均通过的数据。缺失、质量异常或涨跌幅依据不足时不展示价格和涨跌幅。",
            }
        finally:
            session.close()

    return router
