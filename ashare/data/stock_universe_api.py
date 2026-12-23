"""Authenticated, quality-gated all-market stock universe API for V1.3.0."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_

from ashare.database import DataQuality, DailyBar, SessionLocal, Stock


_SORT_COLUMNS = {
    "code": Stock.code,
    "name": Stock.name,
    "industry": Stock.industry,
    "price": DailyBar.close,
    "pct_chg": DailyBar.pct_chg,
    "amount": DailyBar.amount,
    "trade_date": DailyBar.trade_date,
}


def _latest_quality_passed_bars(session, source: str):
    passed = session.query(DataQuality.id).filter(
        DataQuality.code == DailyBar.code,
        DataQuality.trade_date == DailyBar.trade_date,
        DataQuality.source == DailyBar.source,
        DataQuality.adjust_type == DailyBar.adjust_type,
        DataQuality.quality_status == "passed",
    ).correlate(DailyBar).exists()
    failed = session.query(DataQuality.id).filter(
        DataQuality.code == DailyBar.code,
        DataQuality.trade_date == DailyBar.trade_date,
        DataQuality.source == DailyBar.source,
        DataQuality.adjust_type == DailyBar.adjust_type,
        DataQuality.quality_status != "passed",
    ).correlate(DailyBar).exists()
    return (
        session.query(
            DailyBar.code.label("code"),
            func.max(DailyBar.trade_date).label("trade_date"),
        )
        .filter(
            DailyBar.source == source,
            DailyBar.adjust_type == "none",
            passed,
            ~failed,
        )
        .group_by(DailyBar.code)
        .subquery()
    )


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research",
        tags=["research-universe"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("/universe")
    def list_research_universe(
        q: str | None = Query(default=None, max_length=80),
        market: str | None = Query(default=None, pattern="^(sh|sz|bj)$"),
        industry: str | None = Query(default=None, max_length=80),
        listing_status: str = Query(default="listed", pattern="^(listed|delisted|unknown|all)$"),
        trading_status: str | None = Query(default=None, pattern="^(trading|suspended|unknown)$"),
        source: str = Query(default="baostock", min_length=1, max_length=30),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=50, ge=1, le=200),
        sort_by: str = Query(default="code", pattern="^(code|name|industry|price|pct_chg|amount|trade_date)$"),
        sort_order: str = Query(default="asc", pattern="^(asc|desc)$"),
    ):
        session = SessionLocal()
        try:
            latest = _latest_quality_passed_bars(session, source)
            query = (
                session.query(Stock, DailyBar)
                .outerjoin(latest, latest.c.code == Stock.code)
                .outerjoin(
                    DailyBar,
                    and_(
                        DailyBar.code == Stock.code,
                        DailyBar.trade_date == latest.c.trade_date,
                        DailyBar.source == source,
                        DailyBar.adjust_type == "none",
                    ),
                )
            )
            if listing_status != "all":
                query = query.filter(Stock.listing_status == listing_status)
            if q and q.strip():
                needle = q.strip()
                pattern = f"%{needle}%"
                query = query.filter(
                    or_(Stock.code.like(pattern), Stock.name.like(pattern))
                )
            if market:
                query = query.filter(Stock.market == market)
            if industry and industry.strip():
                query = query.filter(Stock.industry.like(f"%{industry.strip()}%"))
            if trading_status == "trading":
                query = query.filter(DailyBar.tradestatus == 1)
            elif trading_status == "suspended":
                query = query.filter(DailyBar.tradestatus == 0)
            elif trading_status == "unknown":
                query = query.filter(
                    or_(DailyBar.id.is_(None), DailyBar.tradestatus.is_(None))
                )

            total = query.with_entities(func.count(Stock.code)).scalar() or 0
            sort_column = _SORT_COLUMNS[sort_by]
            sort_expression = sort_column.desc() if sort_order == "desc" else sort_column.asc()
            rows = (
                query.order_by(sort_expression, Stock.code.asc())
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            items = []
            for stock, bar in rows:
                trade_status = (
                    "unknown" if bar is None or bar.tradestatus is None
                    else "trading" if int(bar.tradestatus) == 1
                    else "suspended" if int(bar.tradestatus) == 0
                    else "unknown"
                )
                items.append({
                    "code": stock.code,
                    "name": stock.name,
                    "market": stock.market,
                    "industry": stock.industry or None,
                    "board": stock.board,
                    "listing_status": stock.listing_status,
                    "trading_status": trade_status,
                    "price": bar.close if bar is not None else None,
                    "pct_chg": bar.pct_chg if bar is not None else None,
                    "amount": bar.amount if bar is not None else None,
                    "volume": bar.volume if bar is not None else None,
                    "trade_date": bar.trade_date.isoformat() if bar is not None else None,
                    "data_source": bar.source if bar is not None else None,
                    "adjust_type": bar.adjust_type if bar is not None else None,
                    "quality_status": "passed" if bar is not None else "unavailable",
                    "collected_at": bar.collected_at.isoformat() if bar is not None and bar.collected_at else None,
                })
            return {
                "items": items,
                "page": page,
                "page_size": page_size,
                "total": int(total),
                "pages": (int(total) + page_size - 1) // page_size,
                "source": source,
                "adjust_type": "none",
                "quality_policy": "latest bar requires an explicit passed quality record and no non-passing record for the same identity",
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail="股票总览查询失败") from exc
        finally:
            session.close()

    return router
