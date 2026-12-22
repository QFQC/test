"""Owner-scoped watchlist summary using only quality-approved persisted bars."""
from __future__ import annotations

from decimal import Decimal
import math

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from ashare.database import DataQuality, DailyBar, SessionLocal, Stock, now_shanghai_naive


def _finite_float(value: Decimal) -> float | None:
    """Convert persisted numeric values without leaking overflow/Infinity to JSON."""
    try:
        converted = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return converted if math.isfinite(converted) else None


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/watchlists/{watchlist_id}/summary", tags=["watchlists"])
    def watchlist_summary(watchlist_id: int, user: dict = Depends(current_user_dependency)):
        request_as_of = now_shanghai_naive()
        as_of_date = request_as_of.date()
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
                latest_date = (
                    session.query(DailyBar.trade_date)
                    .filter(
                        DailyBar.code == code,
                        DailyBar.adjust_type == "none",
                        DailyBar.trade_date <= as_of_date,
                    )
                    .order_by(DailyBar.trade_date.desc())
                    .limit(1).scalar()
                )
                if latest_date is None:
                    counts["missing"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "missing", "reason": "missing_unadjusted_bar"})
                    continue
                latest_rows = session.query(DailyBar).filter(
                    DailyBar.code == code,
                    DailyBar.trade_date == latest_date,
                    DailyBar.adjust_type == "none",
                ).all()
                if len(latest_rows) != 1:
                    counts["unverified"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "unverified",
                                  "trade_date": latest_date.isoformat(),
                                  "reason": "ambiguous_market_sources"})
                    continue
                bar = latest_rows[0]
                if not isinstance(bar.source, str) or not bar.source.strip():
                    counts["unverified"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "unverified",
                                  "trade_date": bar.trade_date.isoformat(),
                                  "reason": "invalid_market_source"})
                    continue
                latest_quality = session.query(DataQuality).filter(
                    DataQuality.code == code,
                    DataQuality.trade_date == bar.trade_date,
                    DataQuality.source == bar.source,
                    DataQuality.adjust_type == "none",
                    DataQuality.checked_at <= request_as_of,
                ).order_by(
                    DataQuality.checked_at.desc(),
                    DataQuality.id.desc(),
                ).first()
                if (bar.quality_status != "passed" or latest_quality is None
                        or latest_quality.quality_status != "passed"):
                    counts["unverified"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "unverified",
                                  "trade_date": bar.trade_date.isoformat(),
                                  "reason": "quality_missing_or_failed"})
                    continue
                try:
                    open_price = Decimal(str(bar.open))
                    high_price = Decimal(str(bar.high))
                    low_price = Decimal(str(bar.low))
                    close = Decimal(str(bar.close))
                    pct = Decimal(str(bar.pct_chg)) if bar.pct_chg is not None else None
                    preclose = Decimal(str(bar.preclose)) if bar.preclose is not None else None
                    volume = Decimal(str(bar.volume)) if bar.volume is not None else None
                    amount = Decimal(str(bar.amount)) if bar.amount is not None else None
                except Exception:
                    open_price = high_price = low_price = Decimal("NaN")
                    close, pct, preclose = Decimal("NaN"), None, None
                    volume = amount = None
                activity_valid = (
                    volume is not None and amount is not None
                    and volume.is_finite() and amount.is_finite()
                    and volume >= 0 and amount >= 0
                )
                if not activity_valid:
                    counts["unverified"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "unverified",
                                  "trade_date": bar.trade_date.isoformat(),
                                  "reason": "invalid_market_activity"})
                    continue
                ohlc = (open_price, high_price, low_price, close)
                ohlc_valid = (
                    all(value.is_finite() and value > 0 for value in ohlc)
                    and high_price >= max(open_price, close)
                    and low_price <= min(open_price, close)
                    and high_price >= low_price
                )
                close_value = _finite_float(close) if ohlc_valid else None
                if close_value is None:
                    counts["unverified"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "unverified",
                                  "trade_date": bar.trade_date.isoformat(),
                                  "reason": "invalid_close"})
                    continue
                if pct is None:
                    if preclose is None or not preclose.is_finite() or preclose <= 0:
                        counts["unverified"] += 1
                        items.append({"code": code, "name": row["name"],
                                      "status": "unverified",
                                      "trade_date": bar.trade_date.isoformat(),
                                      "reason": "missing_valid_preclose"})
                        continue
                    try:
                        pct = (close / preclose - 1) * Decimal("100")
                    except ArithmeticError:
                        counts["unverified"] += 1
                        items.append({"code": code, "name": row["name"],
                                      "status": "unverified",
                                      "trade_date": bar.trade_date.isoformat(),
                                      "reason": "invalid_pct_change"})
                        continue
                pct_value = _finite_float(pct) if pct.is_finite() else None
                if pct_value is None:
                    counts["unverified"] += 1
                    items.append({"code": code, "name": row["name"],
                                  "status": "unverified",
                                  "trade_date": bar.trade_date.isoformat(),
                                  "reason": "invalid_pct_change"})
                    continue
                counts["available"] += 1
                dates.append(bar.trade_date)
                if pct_value > 0:
                    counts["advancing"] += 1
                elif pct_value < 0:
                    counts["declining"] += 1
                else:
                    counts["unchanged"] += 1
                items.append({
                    "code": code, "name": row["name"], "status": "available",
                    "trade_date": bar.trade_date.isoformat(), "source": bar.source,
                    "close": close_value, "pct_change": pct_value,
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
