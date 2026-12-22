"""Authenticated data-center read APIs for V1.3.0 terminal."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func

from ashare.database import CollectTask, DataQuality, DataSource, SessionLocal


def _iso(value):
    return value.isoformat() if value is not None else None


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research/data-center",
        tags=["research-data-center"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("/sources")
    def list_sources():
        session = SessionLocal()
        try:
            rows = session.query(DataSource).order_by(DataSource.source.asc()).all()
            return {"items": [{
                "source": row.source,
                "provider": row.provider,
                "enabled": bool(row.enabled),
                "status": row.status,
                "last_success_at": _iso(row.last_success_at),
                "cooldown_until": _iso(row.cooldown_until),
                "updated_at": _iso(row.updated_at),
            } for row in rows]}
        finally:
            session.close()

    @router.get("/tasks")
    def list_tasks(
        status: str | None = Query(default=None, max_length=20),
        limit: int = Query(default=50, ge=1, le=200),
    ):
        session = SessionLocal()
        try:
            query = session.query(CollectTask)
            if status:
                query = query.filter(CollectTask.status == status)
            rows = query.order_by(CollectTask.id.desc()).limit(limit).all()
            return {"items": [{
                "id": row.id,
                "task_type": row.task_type,
                "source": row.source,
                "status": row.status,
                "total_count": row.total_count,
                "success_count": row.success_count,
                "failed_count": row.failed_count,
                "last_code": row.last_code,
                "start_date": _iso(row.start_date),
                "end_date": _iso(row.end_date),
                "started_at": _iso(row.started_at),
                "finished_at": _iso(row.finished_at),
                "created_at": _iso(row.created_at),
                "has_error": bool(row.error_message),
            } for row in rows]}
        finally:
            session.close()

    @router.get("/coverage")
    def market_coverage(
        start_date=None,
        end_date=None,
        source: str = Query(default="baostock", min_length=1, max_length=30),
        adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
        sample_limit: int = Query(default=100, ge=1, le=500),
        market: str = Query(default="cn", pattern="^(cn|hk)$"),
    ):
        from datetime import date as date_type
        from ashare.database import now_shanghai_naive
        from ashare.data.market_coverage_service import summarize_market_coverage

        today = now_shanghai_naive().date()
        resolved_end = end_date or today
        resolved_start = start_date or (resolved_end - __import__("datetime").timedelta(days=29))
        if not isinstance(resolved_start, date_type) or not isinstance(resolved_end, date_type):
            from fastapi import HTTPException
            raise HTTPException(status_code=422, detail="日期格式无效")
        if resolved_start > resolved_end or resolved_end > today or (resolved_end - resolved_start).days > 365:
            from fastapi import HTTPException
            raise HTTPException(status_code=422, detail="日期范围无效：最多 366 天且不能包含未来日期")
        session = SessionLocal()
        try:
            try:
                return summarize_market_coverage(
                    session, start_date=resolved_start, end_date=resolved_end,
                    source=source, adjust_type=adjust_type,
                    sample_limit=sample_limit, market=market,
                )
            except ValueError as exc:
                from fastapi import HTTPException
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            session.close()

    @router.get("/quality")
    def quality_summary(
        source: str | None = Query(default=None, max_length=30),
        adjust_type: str | None = Query(default=None, pattern="^(qfq|hfq|none)$"),
        limit: int = Query(default=100, ge=1, le=500),
    ):
        session = SessionLocal()
        try:
            query = session.query(
                DataQuality.source,
                DataQuality.adjust_type,
                DataQuality.quality_status,
                func.count(DataQuality.id).label("record_count"),
                func.count(func.distinct(DataQuality.code)).label("stock_count"),
                func.max(DataQuality.trade_date).label("latest_trade_date"),
            )
            if source:
                query = query.filter(DataQuality.source == source)
            if adjust_type:
                query = query.filter(DataQuality.adjust_type == adjust_type)
            rows = query.group_by(
                DataQuality.source,
                DataQuality.adjust_type,
                DataQuality.quality_status,
            ).order_by(
                DataQuality.source.asc(),
                DataQuality.adjust_type.asc(),
                DataQuality.quality_status.asc(),
            ).limit(limit).all()
            return {"items": [{
                "source": row.source,
                "adjust_type": row.adjust_type,
                "quality_status": row.quality_status,
                "record_count": row.record_count,
                "stock_count": row.stock_count,
                "latest_trade_date": _iso(row.latest_trade_date),
            } for row in rows]}
        finally:
            session.close()

    return router
