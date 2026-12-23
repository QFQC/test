"""Authenticated data-center read APIs for V1.3.0 terminal."""
from __future__ import annotations

from datetime import date, timedelta
import json

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy import func

from ashare.database import CollectTask, DataQuality, DataSource, SessionLocal, StockPublicEvent, StockPublicEventScan


def _iso(value):
    return value.isoformat() if value is not None else None


def _scan_pagination_reconciliation(scan):
    reported_total = scan.reported_total_pages
    scanned = scan.pages_scanned or 0
    if scan.page_scan_status == "failed":
        status = "scan_failed"
    elif reported_total is None:
        status = "reported_total_pages_unavailable"
    elif scanned >= reported_total:
        status = "reported_pages_scanned"
    else:
        status = "reported_pages_remaining"
    return {
        "pagination_reconciliation_status": status,
        "reported_pages_remaining": (
            None if reported_total is None else max(0, reported_total - scanned)
        ),
        "pagination_reconciled_to_reported_total": status == "reported_pages_scanned",
    }

def _scan_page_response_digests(scan):
    """Return stored page hashes and whether their count matches received responses."""
    raw = scan.page_response_digests_json
    if raw is None:
        return [], "unavailable"
    try:
        digests = json.loads(raw)
    except (TypeError, ValueError):
        return [], "invalid"
    if not isinstance(digests, list) or any(
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
        for value in digests
    ):
        return [], "invalid"
    return digests, (
        "matched" if len(digests) == (scan.pages_scanned or 0) else "count_mismatch"
    )


def _scan_page_response_digest_metadata(scan):
    digests, status = _scan_page_response_digests(scan)
    return {
        "page_response_digests": digests,
        "page_response_digest_count": len(digests),
        "page_response_digest_count_status": status,
        "page_response_digest_count_matches_pages_scanned": (
            status == "matched" if status != "unavailable" and status != "invalid" else None
        ),
    }



def _require_admin(user):
    from fastapi import HTTPException
    if not isinstance(user, dict) or user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="数据采集任务仅限管理员访问")

def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research/data-center",
        tags=["research-data-center"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("/sources")
    def list_sources(user: dict = Depends(user_dependency)):
        _require_admin(user)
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
        user: dict = Depends(user_dependency),
    ):
        _require_admin(user)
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

    @router.get("/tasks/{task_id}")
    def task_detail(
        task_id: int,
        log_limit: int = Query(default=100, ge=1, le=500),
        user: dict = Depends(user_dependency),
    ):
        """Read task progress and redacted collection logs without changing task state."""
        from fastapi import HTTPException
        from ashare.data.collection_service import get_task_detail

        _require_admin(user)
        result = get_task_detail(task_id, log_limit=log_limit)
        if result is None:
            raise HTTPException(status_code=404, detail="采集任务不存在")
        return result


    @router.post("/tasks/{task_id}/resume", status_code=202)
    def resume_task(task_id: int, background_tasks: BackgroundTasks,
                    user: dict = Depends(user_dependency)):
        """Queue an explicitly requested, administrator-only safe task resume."""
        from fastapi import HTTPException
        from ashare.data.collection_service import resume_collect_task

        _require_admin(user)
        session = SessionLocal()
        try:
            task = session.get(CollectTask, task_id)
            if task is None:
                raise HTTPException(status_code=404, detail="采集任务不存在")
            if task.task_type != "daily_bars" or task.source != "baostock":
                raise HTTPException(status_code=422, detail="当前仅支持恢复 BaoStock 日线采集任务")
            if task.status not in ("interrupted", "failed", "partial"):
                raise HTTPException(status_code=409, detail="仅中断、失败或部分失败任务允许恢复")
        finally:
            session.close()

        background_tasks.add_task(resume_collect_task, task_id)
        return {"task_id": task_id, "status": "resume_queued",
                "message": "恢复请求已提交；任务租约会阻止重复执行器同时认领。"}

    @router.get("/coverage")
    def market_coverage(
        start_date: date | None = None,
        end_date: date | None = None,
        source: str = Query(default="baostock", min_length=1, max_length=30),
        adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
        sample_limit: int = Query(default=100, ge=1, le=500),
        market: str = Query(default="cn", pattern="^(cn|hk)$"),
    ):
        from ashare.database import now_shanghai_naive
        from ashare.data.market_coverage_service import summarize_market_coverage

        today = now_shanghai_naive().date()
        resolved_end = end_date or today
        resolved_start = start_date or (resolved_end - timedelta(days=29))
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

    @router.get("/public-events")
    def public_event_coverage(
        code: str | None = Query(default=None, max_length=10),
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=100, ge=1, le=500),
    ):
        """Read persisted public-event provenance without implying coverage completeness."""
        session = SessionLocal()
        try:
            query = session.query(
                StockPublicEvent.source,
                StockPublicEvent.event_type,
                StockPublicEvent.quality_status,
                func.count(StockPublicEvent.id).label("record_count"),
                func.count(func.distinct(StockPublicEvent.code)).label("stock_count"),
                func.count(func.distinct(StockPublicEvent.source_event_id)).label("source_event_count"),
                func.min(StockPublicEvent.published_at).label("earliest_published_at"),
                func.max(StockPublicEvent.published_at).label("latest_published_at"),
                func.min(StockPublicEvent.available_at).label("earliest_available_at"),
                func.max(StockPublicEvent.available_at).label("latest_available_at"),
                func.min(StockPublicEvent.collected_at).label("first_collected_at"),
                func.max(StockPublicEvent.collected_at).label("last_collected_at"),
            )
            if code:
                from ashare.data.stock_service import normalize_stock_code
                from fastapi import HTTPException
                try:
                    normalized = normalize_stock_code(code)
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
                query = query.filter(StockPublicEvent.code == normalized)
            grouped_query = query.group_by(
                StockPublicEvent.source,
                StockPublicEvent.event_type,
                StockPublicEvent.quality_status,
            ).order_by(
                StockPublicEvent.source.asc(),
                StockPublicEvent.event_type.asc(),
                StockPublicEvent.quality_status.asc(),
            )
            total_groups = grouped_query.order_by(None).count()
            rows = grouped_query.offset(offset).limit(limit).all()
            next_offset = offset + len(rows) if offset + len(rows) < total_groups else None
            return {
                "coverage_status": "unattested",
                "pagination": {
                    "offset": offset,
                    "limit": limit,
                    "total_groups": total_groups,
                    "next_offset": next_offset,
                },
                "coverage_complete": False,
                "coverage_evidence": {
                    "status": "missing",
                    "verified_at": None,
                    "method": None,
                    "note": "尚无独立的来源授权、证券范围、历史区间和事件类型对账证据；数据库记录数量不能证明覆盖完整。",
                },
                "note": "以下仅为已持久化记录的可观测统计，不是来源覆盖率或完整性证明。",
                "items": [{
                    "source": row.source,
                    "event_type": row.event_type,
                    "quality_status": row.quality_status,
                    "record_trust_status": (
                        "unverified_record" if row.quality_status == "unverified"
                        else "record_quality_passed_coverage_unattested" if row.quality_status == "passed"
                        else "record_quality_failed"
                    ),
                    "record_count": row.record_count,
                    "source_event_count": row.source_event_count,
                    "stock_count": row.stock_count,
                    "earliest_published_at": _iso(row.earliest_published_at),
                    "latest_published_at": _iso(row.latest_published_at),
                    "earliest_available_at": _iso(row.earliest_available_at),
                    "latest_available_at": _iso(row.latest_available_at),
                    "first_collected_at": _iso(row.first_collected_at),
                    "last_collected_at": _iso(row.last_collected_at),
                } for row in rows],
            }
        finally:
            session.close()

    @router.get("/public-event-scans")
    def public_event_scans(
        code: str | None = Query(default=None, max_length=10),
        source: str | None = Query(default=None, max_length=50),
        page_scan_status: str | None = Query(default=None, pattern="^(complete|partial|failed)$"),
        period_start: date | None = Query(default=None),
        period_end: date | None = Query(default=None),
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=50, ge=1, le=200),
    ):
        """List persisted CNINFO scan manifests; these are observations, not coverage attestations."""
        from fastapi import HTTPException

        if period_start and period_end and period_start > period_end:
            raise HTTPException(status_code=422, detail="查询日期范围起始日不得晚于结束日")
        session = SessionLocal()
        try:
            query = session.query(StockPublicEventScan)
            if code:
                from ashare.data.stock_service import normalize_stock_code
                try:
                    query = query.filter(StockPublicEventScan.code == normalize_stock_code(code))
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
            if source:
                query = query.filter(StockPublicEventScan.source == source)
            if page_scan_status:
                query = query.filter(StockPublicEventScan.page_scan_status == page_scan_status)
            if period_start:
                query = query.filter(StockPublicEventScan.requested_end_date >= period_start)
            if period_end:
                query = query.filter(StockPublicEventScan.requested_start_date <= period_end)
            total = query.count()
            failure_stage_rows = query.filter(
                StockPublicEventScan.page_scan_status == "failed",
                StockPublicEventScan.failure_stage.isnot(None),
            ).with_entities(
                StockPublicEventScan.failure_stage,
                func.count(StockPublicEventScan.id).label("failure_count"),
            ).group_by(StockPublicEventScan.failure_stage).order_by(
                StockPublicEventScan.failure_stage.asc(),
            ).all()
            failure_type_rows = query.filter(
                StockPublicEventScan.page_scan_status == "failed",
                StockPublicEventScan.failure_type.isnot(None),
            ).with_entities(
                StockPublicEventScan.failure_type,
                func.count(StockPublicEventScan.id).label("failure_count"),
            ).group_by(StockPublicEventScan.failure_type).order_by(
                StockPublicEventScan.failure_type.asc(),
            ).all()
            rows = query.order_by(
                StockPublicEventScan.started_at.desc(),
                StockPublicEventScan.id.desc(),
            ).offset(offset).limit(limit).all()
            next_offset = offset + len(rows) if offset + len(rows) < total else None
            return {
                "coverage_status": "unattested",
                "coverage_complete": False,
                "note": "分页对账状态只比较已扫描页数与来源接口报告的总页数；即使已扫描全部报告页，也不证明来源目录/证券范围/公告类型完整或接口本身无遗漏。扫描失败或未报告总页数时不判定分页对账完成。",
                "filters": {
                    "code": code,
                    "source": source,
                    "page_scan_status": page_scan_status,
                    "period_start": _iso(period_start),
                    "period_end": _iso(period_end),
                },
                "pagination": {"offset": offset, "limit": limit, "total": total, "next_offset": next_offset},
                "failure_summary": {
                    "failed_scan_count": query.filter(
                        StockPublicEventScan.page_scan_status == "failed"
                    ).count(),
                    "by_stage": {row.failure_stage: int(row.failure_count) for row in failure_stage_rows},
                    "by_type": {row.failure_type: int(row.failure_count) for row in failure_type_rows},
                    "failed_scans_without_stage": query.filter(
                        StockPublicEventScan.page_scan_status == "failed",
                        StockPublicEventScan.failure_stage.is_(None),
                    ).count(),
                    "failed_scans_without_type": query.filter(
                        StockPublicEventScan.page_scan_status == "failed",
                        StockPublicEventScan.failure_type.is_(None),
                    ).count(),
                    "note": "按当前筛选范围统计失败扫描总数；阶段/类型分组分别只统计对应字段非空的失败记录，单次扫描只记录最先失败的阶段。",
                },
                "items": [{
                    "id": row.id,
                    "source": row.source,
                    "code": row.code,
                    "requested_period": [row.requested_start_date.isoformat(), row.requested_end_date.isoformat()],
                    "started_at": _iso(row.started_at),
                    "finished_at": _iso(row.finished_at),
                    "reported_total_pages": row.reported_total_pages,
                    "pages_scanned": row.pages_scanned,
                    **_scan_pagination_reconciliation(row),
                    "page_size": row.page_size,
                    "max_pages": row.max_pages,
                    "fetched_count": row.fetched_count,
                    "saved_count": row.saved_count,
                    "page_scan_status": row.page_scan_status,
                    "failure_stage": row.failure_stage,
                    "failure_type": row.failure_type,
                    "query_scope_sha256": row.query_scope_sha256,
                    "page_response_sha256": row.page_response_sha256,
                    **_scan_page_response_digest_metadata(row),
                    "query_parameters": json.loads(row.query_parameters_json),
                } for row in rows],
            }
        finally:
            session.close()

    @router.get("/public-event-scans/{scan_id}/comparisons")
    def compare_public_event_scans(
        scan_id: str,
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=50, ge=1, le=200),
    ):
        """Compare overlapping observations without asserting source coverage."""
        from fastapi import HTTPException

        session = SessionLocal()
        try:
            baseline = session.get(StockPublicEventScan, scan_id)
            if baseline is None:
                raise HTTPException(status_code=404, detail="公告扫描清单不存在")
            candidate_query = session.query(StockPublicEventScan).filter(
                StockPublicEventScan.id != baseline.id,
                StockPublicEventScan.source == baseline.source,
                StockPublicEventScan.code == baseline.code,
                StockPublicEventScan.requested_start_date <= baseline.requested_end_date,
                StockPublicEventScan.requested_end_date >= baseline.requested_start_date,
            )
            total_comparisons = candidate_query.count()
            candidates = candidate_query.order_by(
                StockPublicEventScan.started_at.desc(),
                StockPublicEventScan.id.desc(),
            ).offset(offset).limit(limit).all()
            next_offset = (
                offset + len(candidates)
                if offset + len(candidates) < total_comparisons
                else None
            )
            comparisons = []
            for candidate in candidates:
                overlap_start = max(
                    baseline.requested_start_date, candidate.requested_start_date
                )
                overlap_end = min(
                    baseline.requested_end_date, candidate.requested_end_date
                )
                same_scope = (
                    baseline.query_scope_sha256 == candidate.query_scope_sha256
                )
                same_response = (
                    baseline.page_response_sha256 == candidate.page_response_sha256
                    if same_scope
                    and (baseline.pages_scanned or 0) > 0
                    and (candidate.pages_scanned or 0) > 0
                    and baseline.page_response_sha256 is not None
                    and candidate.page_response_sha256 is not None
                    else None
                )

                baseline_page_digests, baseline_digest_status = _scan_page_response_digests(baseline)
                candidate_page_digests, candidate_digest_status = _scan_page_response_digests(candidate)
                if not same_scope:
                    compared_page_count = 0
                    changed_page_numbers = []
                    page_digest_comparison = "different_query_scope"
                elif "unavailable" in {baseline_digest_status, candidate_digest_status}:
                    compared_page_count = 0
                    changed_page_numbers = []
                    page_digest_comparison = "page_digests_unavailable"
                elif "invalid" in {baseline_digest_status, candidate_digest_status}:
                    compared_page_count = 0
                    changed_page_numbers = []
                    page_digest_comparison = "page_digests_invalid"
                elif "count_mismatch" in {baseline_digest_status, candidate_digest_status}:
                    compared_page_count = 0
                    changed_page_numbers = []
                    page_digest_comparison = "page_digests_incomplete"
                elif not baseline_page_digests and not candidate_page_digests:
                    compared_page_count = 0
                    changed_page_numbers = []
                    page_digest_comparison = "no_page_responses_to_compare"
                else:
                    compared_page_count = min(
                        len(baseline_page_digests), len(candidate_page_digests)
                    )
                    changed_page_numbers = [
                        index + 1
                        for index in range(compared_page_count)
                        if baseline_page_digests[index] != candidate_page_digests[index]
                    ]
                    if changed_page_numbers:
                        page_digest_comparison = "page_digest_changed"
                    elif len(baseline_page_digests) != len(candidate_page_digests):
                        page_digest_comparison = "page_digest_count_changed"
                    else:
                        page_digest_comparison = "same_compared_page_digests"
                pagination_counts_comparable = bool(
                    same_scope
                    and baseline.reported_total_pages is not None
                    and candidate.reported_total_pages is not None
                )
                if not same_scope:
                    pagination_count_comparison = "different_query_scope"
                elif not pagination_counts_comparable:
                    pagination_count_comparison = "reported_total_unavailable"
                elif baseline.reported_total_pages == candidate.reported_total_pages:
                    pagination_count_comparison = "same_reported_page_count"
                else:
                    pagination_count_comparison = "reported_page_count_changed"
                comparisons.append({
                    "scan_id": candidate.id,
                    "requested_period": [
                        candidate.requested_start_date.isoformat(),
                        candidate.requested_end_date.isoformat(),
                    ],
                    "overlap_period": [
                        overlap_start.isoformat(),
                        overlap_end.isoformat(),
                    ],
                    "overlap_days_inclusive": (overlap_end - overlap_start).days + 1,
                    "started_at": _iso(candidate.started_at),
                    "page_scan_status": candidate.page_scan_status,
                    "failure_stage": candidate.failure_stage,
                    "failure_type": candidate.failure_type,
                    "reported_total_pages": candidate.reported_total_pages,
                    "baseline_reported_total_pages": baseline.reported_total_pages,
                    "reported_total_pages_delta": (
                        candidate.reported_total_pages - baseline.reported_total_pages
                        if pagination_counts_comparable else None
                    ),
                    "pagination_count_comparison": pagination_count_comparison,
                    "pages_scanned": candidate.pages_scanned,
                    "baseline_pages_scanned": baseline.pages_scanned,
                    "pages_scanned_delta": (
                        candidate.pages_scanned - baseline.pages_scanned
                        if same_scope else None
                    ),
                    **_scan_pagination_reconciliation(candidate),
                    "fetched_count": candidate.fetched_count,
                    "saved_count": candidate.saved_count,
                    "same_query_scope": same_scope,
                    "same_page_response_digest": same_response,
                    "page_digest_comparison": page_digest_comparison,
                    "compared_page_count": compared_page_count,
                    "changed_page_numbers": changed_page_numbers,
                    "baseline_page_digest_count": len(baseline_page_digests),
                    "candidate_page_digest_count": len(candidate_page_digests),
                    "baseline_page_digest_count_status": baseline_digest_status,
                    "candidate_page_digest_count_status": candidate_digest_status,
                    "baseline_page_digest_count_matches_pages_scanned": (
                        baseline_digest_status == "matched"
                        if baseline_digest_status not in {"unavailable", "invalid"} else None
                    ),
                    "candidate_page_digest_count_matches_pages_scanned": (
                        candidate_digest_status == "matched"
                        if candidate_digest_status not in {"unavailable", "invalid"} else None
                    ),
                    "observation_comparison": (
                        "same_scope_same_digest" if same_scope and same_response
                        else "same_scope_changed_digest" if same_scope
                        else "overlapping_scope_different_definition"
                    ),
                })
            return {
                "baseline_scan_id": baseline.id,
                "code": baseline.code,
                "coverage_status": "unattested",
                "coverage_complete": False,
                "comparison_count": len(comparisons),
                "pagination": {
                    "offset": offset,
                    "limit": limit,
                    "total_comparisons": total_comparisons,
                    "next_offset": next_offset,
                },
                "comparisons": comparisons,
                "note": "重叠扫描仅用于比较查询范围、分页状态和响应摘要；分页对账只以接口报告的总页数为边界，摘要相同或扫描完全部报告页均不证明来源目录/证券范围/公告类型完整。",
            }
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
