"""Orchestrate a durable market-wide refresh as a leased parent task.

This module is intentionally not executed during development. Runtime calls
perform live Baostock requests and write to the configured application DB.
"""
import json
import uuid
from collections import deque
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import and_, or_, update

from ashare.database import (
    CollectLog,
    CollectTask,
    DailyBar,
    SessionLocal,
    now_shanghai_naive,
)
from ashare.data.task_lease import (
    TaskLeaseHeartbeat,
    TaskLeaseLostError,
    TASK_LEASE_STALE_SECONDS,
    validate_task_lease,
)
from ashare.data.market_refresh_events import (
    EVENT_SOURCE,
    append_event,
    iter_events,
    read_events,
    rebuild_state,
)

PARENT_TASK_TYPE = "market_refresh"
SOURCE = "baostock"
STALE_SECONDS = TASK_LEASE_STALE_SECONDS


def _find_circular_reference(value, path="$", active=None):
    """Return the path of a true container cycle, without flagging shared values."""
    if active is None:
        active = {}
    if not isinstance(value, (dict, list, tuple)):
        return None

    marker = id(value)
    if marker in active:
        return f"{path} -> {active[marker]}"
    active[marker] = path
    try:
        if isinstance(value, dict):
            items = value.items()
            for key, item in items:
                found = _find_circular_reference(
                    item, f"{path}[{key!r}]", active
                )
                if found:
                    return found
        else:
            for index, item in enumerate(value):
                found = _find_circular_reference(
                    item, f"{path}[{index}]", active
                )
                if found:
                    return found
    finally:
        active.pop(marker, None)
    return None


def _today():
    return now_shanghai_naive().date()


def _parse_option_date(value, field, *, required=False):
    if value is None:
        if required:
            raise ValueError(f"{field} 必须提供")
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 日期字符串")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 日期字符串") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{field} 必须使用 YYYY-MM-DD 格式")
    return parsed


def _snapshot_options(options):
    if options is not None and not isinstance(options, dict):
        raise ValueError("刷新参数必须是字典")
    value = dict(options or {})
    allowed_keys = {
        "scope", "pool_id", "codes", "mode", "active_only", "adjust_type",
        "calendar_start_date", "calendar_end_date", "start_date", "end_date",
        "include_current_trade_day",
    }
    unknown_keys = sorted(set(value) - allowed_keys)
    if unknown_keys:
        raise ValueError(f"刷新参数包含未知字段：{unknown_keys}")
    value.setdefault("scope", "all")
    value.setdefault("mode", "incremental")
    value.setdefault("active_only", True)
    value.setdefault("adjust_type", "qfq")
    if value["adjust_type"] not in ("qfq", "hfq", "none"):
        raise ValueError("adjust_type 仅支持 qfq、hfq、none")
    value.setdefault("calendar_start_date", "2020-01-01")
    value.setdefault("calendar_end_date", _today().isoformat())
    value.setdefault("include_current_trade_day", False)

    if not isinstance(value["include_current_trade_day"], bool):
        raise ValueError("include_current_trade_day 必须是布尔值")
    if value["include_current_trade_day"] and value["mode"] != "incremental":
        raise ValueError("include_current_trade_day 仅适用于 incremental 模式")
    if value["include_current_trade_day"] and value.get("end_date") is not None:
        raise ValueError("include_current_trade_day 不能与显式 end_date 同时使用")

    if value["scope"] not in ("all", "pool", "codes"):
        raise ValueError("scope 仅支持 all、pool、codes")
    if value["mode"] not in ("incremental", "history"):
        raise ValueError("mode 仅支持 incremental、history")
    if not isinstance(value["active_only"], bool):
        raise ValueError("active_only 必须是布尔值")

    if value["scope"] != "pool" and "pool_id" in value:
        raise ValueError("仅 scope=pool 时允许提供 pool_id")
    if value["scope"] != "codes" and "codes" in value:
        raise ValueError("仅 scope=codes 时允许提供 codes")

    if value["scope"] == "pool":
        pool_id = value.get("pool_id")
        if isinstance(pool_id, bool) or not isinstance(pool_id, int) or pool_id <= 0:
            raise ValueError("pool 范围必须提供正整数 pool_id")

    if value["scope"] == "codes":
        codes = value.get("codes")
        if (
            not isinstance(codes, (list, tuple))
            or not codes
            or any(
                not isinstance(code, str)
                or not code
                or code != code.strip()
                for code in codes
            )
        ):
            raise ValueError("codes 范围必须提供非空、格式正确的股票代码列表")
        if len(codes) != len(set(codes)):
            raise ValueError("codes 范围不能包含重复股票代码")
        value["codes"] = list(codes)

    calendar_start = _parse_option_date(
        value["calendar_start_date"], "calendar_start_date", required=True
    )
    calendar_end = _parse_option_date(
        value["calendar_end_date"], "calendar_end_date", required=True
    )
    if calendar_start > calendar_end:
        raise ValueError("calendar_start_date 不能晚于 calendar_end_date")

    start = _parse_option_date(
        value.get("start_date"),
        "start_date",
        required=value["mode"] == "history",
    )
    end = _parse_option_date(value.get("end_date"), "end_date")
    if start is not None and end is not None and start > end:
        raise ValueError("start_date 不能晚于 end_date")

    if start is not None:
        value["start_date"] = start.isoformat()
    if end is not None:
        value["end_date"] = end.isoformat()
    value["calendar_start_date"] = calendar_start.isoformat()
    value["calendar_end_date"] = calendar_end.isoformat()
    return value


QUALITY_AUDIT_ROW_BATCH_SIZE = 2000
QUALITY_AUDIT_CODE_BATCH_SIZE = 500


def _iter_market_quality_audit_batches(
    quality_scopes,
    *,
    batch_size=QUALITY_AUDIT_ROW_BATCH_SIZE,
    code_batch_size=QUALITY_AUDIT_CODE_BATCH_SIZE,
):
    """Yield bounded quality-audit batches using keyset pagination."""
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    if isinstance(code_batch_size, bool) or not isinstance(code_batch_size, int) or code_batch_size < 1:
        raise ValueError("code_batch_size must be a positive integer")

    for codes, start_date, end_date, adjust_type in quality_scopes:
        for offset in range(0, len(codes), code_batch_size):
            code_batch = codes[offset:offset + code_batch_size]
            after_id = 0
            while True:
                session = SessionLocal()
                try:
                    rows = (
                        session.query(DailyBar)
                        .filter(
                            DailyBar.id > after_id,
                            DailyBar.code.in_(code_batch),
                            DailyBar.trade_date >= start_date,
                            DailyBar.trade_date <= end_date,
                            DailyBar.source == SOURCE,
                            DailyBar.adjust_type == adjust_type,
                        )
                        .order_by(DailyBar.id.asc())
                        .limit(batch_size)
                        .all()
                    )
                    batch = [{
                        "code": row.code,
                        "trade_date": row.trade_date,
                        "open": row.open,
                        "high": row.high,
                        "low": row.low,
                        "close": row.close,
                        "volume": row.volume,
                        "amount": row.amount,
                        "preclose": row.preclose,
                        "turn": row.turn,
                        "tradestatus": row.tradestatus,
                        "pct_chg": row.pct_chg,
                        "source": row.source,
                        "adjust_type": row.adjust_type,
                    } for row in rows]
                    if rows:
                        after_id = rows[-1].id
                finally:
                    session.close()
                if not batch:
                    break
                yield batch


def _persist_market_quality_audit(
    task_id, worker_id, lease_version, quality_scopes, check_daily_bars
):
    """Persist bounded quality batches only while the parent lease is owned."""
    totals = {"total": 0, "passed": 0, "failed": 0}
    session = SessionLocal()
    try:
        for quality_batch in _iter_market_quality_audit_batches(quality_scopes):
            with session.begin():
                report = check_daily_bars(
                    pd.DataFrame(quality_batch),
                    persist=True,
                    session=session,
                    before_persist=lambda: validate_task_lease(
                        session, task_id, worker_id, lease_version
                    ),
                )
                for key in totals:
                    totals[key] += int(report.get(key, 0))
            session.expunge_all()
            del quality_batch, report
    finally:
        session.close()
    return totals


def _daily_plan_options(options):
    """Resolve the scheduler's end date after the trade calendar is refreshed."""
    resolved = dict(options)
    if resolved.get("include_current_trade_day"):
        from ashare.data.trade_calendar_service import previous_trade_day

        latest_trade_day = previous_trade_day(
            _today(), market="CN", include_current=True
        )
        if latest_trade_day is None:
            raise RuntimeError("交易日历中没有可用的最新交易日")
        resolved["end_date"] = latest_trade_day.isoformat()
    return resolved


def create_market_refresh(options=None):
    """Create a parent task and its first event in one transaction."""
    options = _snapshot_options(options)
    worker_id = str(uuid.uuid4())
    session = SessionLocal()
    try:
        with session.begin():
            active_task_id = session.query(CollectTask.id).filter(
                CollectTask.task_type == PARENT_TASK_TYPE,
                CollectTask.status.in_(("running", "resuming")),
            ).order_by(CollectTask.id.asc()).limit(1).scalar()
            if active_task_id is not None:
                raise RuntimeError(
                    f"已有行情刷新父任务正在执行：{active_task_id}；"
                    "请先恢复或确认该任务已结束，禁止并行创建全市场刷新任务"
                )
            task = CollectTask(
                task_type=PARENT_TASK_TYPE,
                source=SOURCE,
                adjust_type=options.get("adjust_type", "qfq"),
                status="running",
                total_count=7,
                success_count=0,
                failed_count=0,
                started_at=now_shanghai_naive(),
                worker_id=worker_id,
                heartbeat_at=now_shanghai_naive(),
                lease_version=1,
            )
            session.add(task)
            session.flush()
            append_event(
                session,
                task.id,
                "created",
                {"options": options, "worker_id": worker_id},
            )
        return {
            "task_id": task.id,
            "worker_id": worker_id,
            "lease_version": 1,
            "status": "running",
        }
    finally:
        session.close()


def _load_parent(task_id):
    session = SessionLocal()
    try:
        task = session.get(CollectTask, task_id)
        if task is None:
            raise ValueError(f"父任务不存在：{task_id}")
        if task.task_type != PARENT_TASK_TYPE:
            raise ValueError(f"任务 {task_id} 不是 market_refresh 父任务")
        return {
            "id": task.id,
            "status": task.status,
            "worker_id": task.worker_id,
            "lease_version": task.lease_version,
            "heartbeat_at": task.heartbeat_at,
        }
    finally:
        session.close()


def _claim_parent(task_id):
    worker_id = str(uuid.uuid4())
    stale_before = now_shanghai_naive() - timedelta(seconds=STALE_SECONDS)
    session = SessionLocal()
    try:
        with session.begin():
            result = session.execute(
                update(CollectTask)
                .where(
                    CollectTask.id == task_id,
                    CollectTask.task_type == PARENT_TASK_TYPE,
                    or_(
                        CollectTask.status.in_(("interrupted", "failed", "partial")),
                        and_(
                            CollectTask.status.in_(("running", "resuming")),
                            or_(
                                CollectTask.heartbeat_at.is_(None),
                                CollectTask.heartbeat_at <= stale_before,
                            ),
                        ),
                    ),
                )
                .values(
                    status="resuming",
                    worker_id=worker_id,
                    heartbeat_at=now_shanghai_naive(),
                    lease_version=CollectTask.lease_version + 1,
                    finished_at=None,
                )
            )
            if result.rowcount != 1:
                raise RuntimeError("父任务仍由其他执行器持有，或当前状态不可恢复")
            task = session.get(CollectTask, task_id)
            return worker_id, task.lease_version
    finally:
        session.close()


def _parent_event(task_id, worker_id, lease_version, event_type, payload):
    session = SessionLocal()
    try:
        with session.begin():
            validate_task_lease(session, task_id, worker_id, lease_version)
            return append_event(session, task_id, event_type, payload)
    finally:
        session.close()


def _set_status(task_id, worker_id, lease_version, status, error=None):
    session = SessionLocal()
    try:
        with session.begin():
            validate_task_lease(session, task_id, worker_id, lease_version)
            task = session.get(CollectTask, task_id)
            task.status = status
            task.error_message = error
            if status in ("completed", "partial", "failed", "interrupted"):
                task.finished_at = now_shanghai_naive()
                task.worker_id = None
                task.heartbeat_at = None
            append_event(
                session, task_id, "parent_status",
                {"status": status, "error": error},
                level="ERROR" if status in ("failed", "interrupted") else "INFO",
            )
    finally:
        session.close()


def _append_stage_event(session, task_id, stage, event_type, payload):
    """Persist a stage event and derive parent counters from unique stage events."""
    append_event(
        session, task_id, event_type,
        {"stage": stage, **payload},
        level="ERROR" if event_type == "stage_failed" else "INFO",
    )
    state = rebuild_state(read_events(session, task_id))
    stage_status = state.get("stage_status", {})
    task = session.get(CollectTask, task_id)
    task.success_count = sum(
        status == "completed" for status in stage_status.values()
    )
    task.failed_count = sum(
        status == "failed" for status in stage_status.values()
    )


def _record_stage(task_id, worker_id, lease_version, stage, event_type, payload):
    session = SessionLocal()
    try:
        with session.begin():
            validate_task_lease(session, task_id, worker_id, lease_version)
            _append_stage_event(session, task_id, stage, event_type, payload)
    finally:
        session.close()



def _assert_parent_lease(task_id, worker_id, lease_version):
    """Fail fast before child work when this executor no longer owns the parent."""
    session = SessionLocal()
    try:
        validate_task_lease(session, task_id, worker_id, lease_version)
    finally:
        session.close()


def _load_parent_state(task_id):
    session = SessionLocal()
    try:
        return rebuild_state(read_events(session, task_id))
    finally:
        session.close()


def _quality_scopes(plan):
    """Return per-group quality ranges; incremental groups may start on different dates."""
    return [
        (
            [code.replace(".", "") for code in group["codes"]],
            date.fromisoformat(group["start_date"]),
            date.fromisoformat(group["end_date"]),
            plan.get("adjust_type", "qfq"),
        )
        for group in plan["groups"] if group.get("codes")
    ]


def _safe_child_task_summary(result):
    """Keep durable parent events to bounded, non-sensitive child metadata."""
    if not isinstance(result, dict):
        return {"status": "unknown"}
    summary = {
        key: result[key]
        for key in (
            "task_id", "status", "total_count", "success_count",
            "failed_count", "reused",
        )
        if key in result
    }
    errors = result.get("error_messages")
    if isinstance(errors, (list, tuple)):
        summary["error_count"] = len(errors)
    return summary


def _execute_daily_stage(
    task_id, worker_id, lease_version, options, state,
    plan_daily_bar_update, collect_daily_bars,
):
    """Resume daily groups from durable child links without creating duplicates."""
    from datetime import date, timedelta
    from sqlalchemy import select
    from ashare.database import CollectTaskItem
    from ashare.data.collection_service import resume_collect_task
    from ashare.source_manager import is_source_available

    plan = state.get("plan")
    if plan is None:
        plan = plan_daily_bar_update(
            scope=options["scope"],
            pool_id=options.get("pool_id"),
            codes=options.get("codes"),
            mode=options["mode"],
            start_date=options.get("start_date"),
            end_date=options.get("end_date"),
            active_only=options["active_only"],
            adjust_type=options.get("adjust_type", "qfq"),
        )
        _parent_event(
            task_id, worker_id, lease_version,
            "plan_created", {"plan": plan},
        )

    records = {
        record["group_index"]: record
        for record in state.get("child_task_records", [])
    }
    child_results = []
    child_errors = []

    for group_index, group in enumerate(plan["groups"], start=1):
        _assert_parent_lease(task_id, worker_id, lease_version)
        codes = group.get("codes") or []
        if not codes:
            continue

        record = records.get(group_index)
        if record is None:
            if not is_source_available(SOURCE):
                child_errors.append({
                    "group": group_index,
                    "status": "deferred",
                    "error": "Baostock 当前不可用或处于冷却期，等待后续恢复",
                })
                break
            def on_child_created(child_task, child_session):
                validate_task_lease(
                    child_session, task_id, worker_id, lease_version
                )
                append_event(
                    child_session, task_id, "child_task_created",
                    {
                        "child_task_id": child_task.id,
                        "group_index": group_index,
                        "start_date": group["start_date"],
                        "end_date": group["end_date"],
                        "codes": codes,
                        "adjust_type": plan.get("adjust_type", "qfq"),
                    },
                )

            try:
                result = collect_daily_bars(
                    codes=codes,
                    start_date=group["start_date"],
                    end_date=group["end_date"],
                    task_created_callback=on_child_created,
                    adjust_type=plan.get("adjust_type", "qfq"),
                )
                _assert_parent_lease(task_id, worker_id, lease_version)
                child_summary = _safe_child_task_summary(result)
                child_results.append(child_summary)
                if result.get("status") != "completed":
                    child_errors.append({
                        "group": group_index,
                        "task_id": result.get("task_id"),
                        "status": result.get("status"),
                        "error_count": child_summary.get("error_count", 0),
                    })
            except TaskLeaseLostError:
                # Losing the parent lease is a hard stop, never a recoverable
                # child-group failure. Continuing could let a stale worker
                # advance later stages after another worker has taken over.
                raise
            except Exception as exc:
                child_errors.append({
                    "group": group_index,
                    "exception_type": type(exc).__name__,
                    "message": str(exc)[:1000],
                })
            continue

        child_id = record["child_task_id"]
        session = SessionLocal()
        try:
            child = session.get(CollectTask, child_id)
            if child is None:
                raise RuntimeError(
                    f"父任务关联的子任务不存在：child_task_id={child_id}"
                )
            if (
                child.task_type != "daily_bars"
                or child.source != SOURCE
                or child.adjust_type != plan.get("adjust_type", "qfq")
                or child.start_date != date.fromisoformat(group["start_date"])
                or child.end_date != date.fromisoformat(group["end_date"])
            ):
                raise RuntimeError(
                    f"子任务元数据与持久化计划不一致：child_task_id={child_id}"
                )
            item_codes = session.scalars(
                select(CollectTaskItem.code)
                .where(CollectTaskItem.task_id == child_id)
                .order_by(CollectTaskItem.code)
            ).all()
            if sorted(item_codes) != sorted(codes):
                raise RuntimeError(
                    f"子任务股票列表与持久化计划不一致：child_task_id={child_id}"
                )
            child_status = child.status
            heartbeat_at = child.heartbeat_at
        finally:
            session.close()

        if child_status == "completed":
            child_results.append({
                "task_id": child_id, "status": "completed",
                "reused": True,
            })
            continue

        if child_status in ("running", "resuming"):
            stale_before = now_shanghai_naive() - timedelta(seconds=STALE_SECONDS)
            if heartbeat_at is not None and heartbeat_at > stale_before:
                raise RuntimeError(
                    f"日线子任务仍由活动执行器持有，拒绝并发恢复：child_task_id={child_id}"
                )

        if child_status not in (
            "interrupted", "failed", "partial", "running", "resuming"
        ):
            raise RuntimeError(
                f"子任务状态无法安全恢复：child_task_id={child_id}, status={child_status}"
            )

        # Completed children are reusable without a live provider connection.
        if not is_source_available(SOURCE):
            child_errors.append({
                "group": group_index,
                "task_id": child_id,
                "status": "deferred",
                "error": "Baostock 当前不可用或处于冷却期，等待后续恢复",
            })
            break

        # Revalidate immediately before and after resuming an existing child.
        _assert_parent_lease(task_id, worker_id, lease_version)
        result = resume_collect_task(child_id)
        _assert_parent_lease(task_id, worker_id, lease_version)
        child_summary = _safe_child_task_summary(result)
        child_results.append(child_summary)
        if result.get("status") != "completed":
            child_errors.append({
                "group": group_index,
                "task_id": child_id,
                "status": result.get("status"),
                "error_count": child_summary.get("error_count", 0),
            })

    daily_result = {
        "adjust_type": plan.get("adjust_type", "qfq"),
        "planned_count": plan.get("planned_count", 0),
        "skipped_count": plan.get("skipped_count", 0),
        "child_task_count": len(child_results),
        "child_results": child_results,
        "errors": child_errors,
        "skipped": plan.get("skipped", []),
    }
    _record_stage(
        task_id, worker_id, lease_version,
        "daily_bars",
        "stage_failed" if child_errors else "stage_finished",
        {
            "error": f"{len(child_errors)} 个日线分组尚未完成",
            "result": daily_result,
        }
        if child_errors else {"result": daily_result},
    )
    return plan, daily_result, child_errors


def _register_default_sources_with_lease(task_id, worker_id, lease_version):
    """Commit default source registration only under the current parent lease."""
    from ashare.source_manager import register_default_sources

    session = SessionLocal()
    try:
        with session.begin():
            validate_task_lease(session, task_id, worker_id, lease_version)
            register_default_sources(session=session)
    finally:
        session.close()


def _append_resumed_stage_warnings(stage_results, warnings):
    """Reconstruct warnings from already-finished stages during parent replay."""
    stock_result = stage_results.get("stock_basic", {})
    if stock_result.get("industry_error"):
        warnings.append("行业分类刷新失败：" + stock_result["industry_error"])
    valuation_result = stage_results.get("valuation_snapshot", {})
    if valuation_result.get("status") == "failed":
        warnings.append("全市场估值与历史 ST 快照采集失败")


def _run_stages(task_id, worker_id, lease_version, options, state=None):
    """Execute stages sequentially. Child tasks remain independently leased."""
    from ashare.data.baostock_provider import BaostockProvider
    from ashare.data.stock_service import sync_stock_basic
    from ashare.data.trade_calendar_service import sync_trade_calendar
    from ashare.data.market_data_service import plan_daily_bar_update
    from ashare.data.collection_service import collect_daily_bars
    from ashare.data.data_quality_service import check_daily_bars
    from ashare.data.market_integrity_service import check_daily_bar_integrity

    state = state or _load_parent_state(task_id)
    stage_results = dict(state.get("stage_results", {}))
    warnings = []
    _append_resumed_stage_warnings(stage_results, warnings)

    _register_default_sources_with_lease(task_id, worker_id, lease_version)

    def start(stage):
        _record_stage(task_id, worker_id, lease_version, stage, "stage_started", {})

    def finish(stage, result):
        stage_results[stage] = result
        _record_stage(
            task_id, worker_id, lease_version, stage,
            "stage_finished", {"result": result},
        )

    if "stock_basic" in state.get("finished_stages", []):
        stage_results["stock_basic"] = state["stage_results"].get("stock_basic", {})
    else:
        # Stage 1: stock master and industry.
        start("stock_basic")
        with BaostockProvider() as provider:
            basic = provider.query_stock_basic()
            try:
                industry = provider.query_stock_industry()
                industry_error = None
            except Exception as exc:
                industry = None
                industry_error = type(exc).__name__

        session = SessionLocal()
        try:
            with session.begin():
                validate_task_lease(session, task_id, worker_id, lease_version)
                stock_result = sync_stock_basic(basic, industry_df=industry, session=session)
                _append_stage_event(session, task_id, "stock_basic", "stage_finished", {
                    "result": {
                        "processed": stock_result["processed"],
                        "industry_available": industry is not None,
                        "industry_error": industry_error,
                    },
                })
        finally:
            session.close()
        if industry_error:
            warnings.append("行业分类刷新失败：" + industry_error)
        stage_results["stock_basic"] = {
            "processed": stock_result["processed"],
            "industry_available": industry is not None,
            "industry_error": industry_error,
        }

    if "trade_calendar" in state.get("finished_stages", []):
        stage_results["trade_calendar"] = state["stage_results"].get("trade_calendar", {})
    else:
        # Stage 2: calendar must finish before an implicit daily plan is generated.
        start("trade_calendar")
        calendar_start = date.fromisoformat(str(options["calendar_start_date"]))
        calendar_end = date.fromisoformat(str(options["calendar_end_date"]))
        if calendar_start > calendar_end:
            raise ValueError("calendar_start_date 不能晚于 calendar_end_date")
        with BaostockProvider() as provider:
            calendar = provider.query_trade_dates(
                start_date=calendar_start.isoformat(),
                end_date=calendar_end.isoformat(),
            )
        if calendar is None or calendar.empty:
            raise RuntimeError("Baostock 未返回交易日历，拒绝继续")
        session = SessionLocal()
        try:
            with session.begin():
                validate_task_lease(session, task_id, worker_id, lease_version)
                calendar_result = sync_trade_calendar(
                    calendar, market="CN", source=SOURCE, session=session
                )
                _append_stage_event(session, task_id, "trade_calendar", "stage_finished", {
                    "result": {
                        "processed": calendar_result["processed"],
                        "start_date": calendar_result["start_date"].isoformat(),
                        "end_date": calendar_result["end_date"].isoformat(),
                    },
                })
        finally:
            session.close()
        stage_results["trade_calendar"] = {
            "processed": calendar_result["processed"],
            "start_date": calendar_result["start_date"].isoformat(),
            "end_date": calendar_result["end_date"].isoformat(),
        }

    # Stage 3: scheduled refreshes include today's session when the refreshed
    # calendar confirms it is a trading day; holidays fall back to the latest
    # prior session. Manual/history jobs retain their explicit/default date rules.
    daily_options = _daily_plan_options(options)
    if (
        "daily_bars" in state.get("finished_stages", [])
        and state.get("plan") is not None
    ):
        plan = state["plan"]
        daily_result = state.get("stage_results", {}).get("daily_bars", {})
        child_errors = daily_result.get("errors", [])
    else:
        start("daily_bars")
        plan, daily_result, child_errors = _execute_daily_stage(
            task_id, worker_id, lease_version, daily_options, state,
            plan_daily_bar_update, collect_daily_bars,
        )
        stage_results["daily_bars"] = daily_result
        # Reload the journal after restarting daily_bars: the new stage_started
        # event invalidates all downstream audits that were based on old bars.
        state = _load_parent_state(task_id)
        stage_results = dict(state.get("stage_results", {}))
        warnings = []
        _append_resumed_stage_warnings(stage_results, warnings)
    if child_errors or plan.get("skipped"):
        warnings.append("日线采集存在失败分组或跳过股票")
    if plan.get("planned_count", 0) == 0:
        warnings.append("本次日线计划为空，没有可执行的采集分组")

    # Stage 4: point-in-time all-market valuation and ST snapshot.
    if "valuation_snapshot" in state.get("finished_stages", []):
        stage_results["valuation_snapshot"] = state["stage_results"].get(
            "valuation_snapshot", {}
        )
    else:
        start("valuation_snapshot")
        try:
            from ashare.data.valuation_snapshot_service import (
                sync_daily_valuation_snapshot,
            )

            snapshot_date = date.fromisoformat(plan["end_date"])
            with BaostockProvider() as provider:
                valuation_snapshot = provider.get_daily_market_snapshot(
                    snapshot_date
                )

            session = SessionLocal()
            try:
                with session.begin():
                    validate_task_lease(
                        session, task_id, worker_id, lease_version
                    )
                    valuation_result = sync_daily_valuation_snapshot(
                        valuation_snapshot,
                        snapshot_date,
                        session=session,
                    )
                    valuation_stage_result = {
                        "status": "completed",
                        "trade_date": snapshot_date.isoformat(),
                        "processed": valuation_result["processed"],
                        "inserted": valuation_result["inserted"],
                        "updated": valuation_result["updated"],
                    }
                    _append_stage_event(
                        session,
                        task_id,
                        "valuation_snapshot",
                        "stage_finished",
                        {"result": valuation_stage_result},
                    )
            finally:
                session.close()
            stage_results["valuation_snapshot"] = valuation_stage_result
        except Exception as exc:
            _record_stage(
                task_id,
                worker_id,
                lease_version,
                "valuation_snapshot",
                "stage_failed",
                {"error": type(exc).__name__, "message": str(exc)[:1000]},
            )
            stage_results["valuation_snapshot"] = {
                "status": "failed",
                "error": type(exc).__name__,
                "message": str(exc)[:1000],
            }
            warnings.append("全市场估值与历史 ST 快照采集失败")

    # Stage 5: replay a completed quality audit from its durable summary.
    if "data_quality" in state.get("finished_stages", []):
        quality_result = state.get("stage_results", {}).get("data_quality", {})
    else:
        start("data_quality")
        quality_scopes = _quality_scopes(plan)
        quality = _persist_market_quality_audit(
            task_id, worker_id, lease_version, quality_scopes, check_daily_bars
        )
        quality_result = {
            "total": quality["total"],
            "passed": quality["passed"],
            "failed": quality["failed"],
        }
        finish("data_quality", quality_result)
    if int(quality_result.get("failed", 0) or 0) > 0:
        warnings.append("日线数据质量检查发现异常")

    # Stage 6: replay completed integrity checks without rescanning history.
    if "market_integrity" in state.get("finished_stages", []):
        integrity_result = state.get("stage_results", {}).get(
            "market_integrity", {}
        )
    else:
        start("market_integrity")
        integrity_results = []
        integrity_errors = []
        for group in plan["groups"]:
            if group.get("kind") == "index":
                # Benchmark indices are not members of the stock master; their
                # row-level data quality is still checked in the shared audit.
                continue
            internal_codes = [code.replace(".", "") for code in group["codes"]]
            try:
                report = check_daily_bar_integrity(
                    internal_codes,
                    group["start_date"],
                    group["end_date"],
                    source=SOURCE,
                    adjust_type=plan.get("adjust_type", "qfq"),
                    market="cn",
                    include_details=False,
                )
                integrity_results.append({
                    "total_count": report["total_count"],
                    "passed_count": report["passed_count"],
                    "warning_count": report["warning_count"],
                    "unverifiable_count": report["unverifiable_count"],
                })
            except Exception as exc:
                integrity_errors.append(type(exc).__name__)
        integrity_result = {
            "groups_checked": len(integrity_results),
            "results": integrity_results,
            "errors": integrity_errors,
        }
        finish("market_integrity", integrity_result)

    if integrity_result.get("errors"):
        warnings.append("行情完整性检查执行失败")
    if any(
        item.get("warning_count") or item.get("unverifiable_count")
        for item in integrity_result.get("results", [])
        if isinstance(item, dict)
    ):
        warnings.append("行情完整性检查存在 warning 或 unverifiable")

    # Stage 7: finalize.
    start("finalize")
    final_status = "partial" if warnings else "completed"
    # Snapshot prior stage results before finish() inserts the finalize
    # result into stage_results; never embed the dict into itself.
    final_stage_results = dict(stage_results)
    finalize_result = {
        "status": final_status,
        "warnings": list(warnings),
        "stage_results": final_stage_results,
    }
    circular_path = _find_circular_reference(finalize_result)
    if circular_path:
        raise ValueError(
            "finalize result contains a circular reference at " + circular_path
        )
    try:
        json.dumps(
            finalize_result,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "finalize result is not JSON serializable: "
            f"{type(exc).__name__}"
        ) from exc
    finish("finalize", finalize_result)
    return {
        "status": final_status,
        "warnings": warnings,
        "stage_results": stage_results,
    }


def _active_stage_for_failure(state):
    """Return the stage that still owns an unfinished attempt, if any."""
    stage = state.get("stage")
    if stage and state.get("stage_status", {}).get(stage) == "running":
        return stage
    return None


def run_market_refresh(task_id, worker_id=None, lease_version=None):
    """Run a newly-created parent task or a task already claimed by resume."""
    parent = _load_parent(task_id)
    if worker_id is None:
        worker_id = parent["worker_id"]
    if lease_version is None:
        lease_version = parent["lease_version"]
    if not worker_id:
        raise ValueError("父任务缺少 worker_id")

    session = SessionLocal()
    try:
        events = read_events(session, task_id)
        state = rebuild_state(events)
        if state["options"] is None:
            raise RuntimeError("父任务事件中缺少参数快照")
        options = state["options"]
    finally:
        session.close()

    heartbeat = TaskLeaseHeartbeat(task_id, worker_id, lease_version)
    try:
        with heartbeat:
            result = _run_stages(task_id, worker_id, lease_version, options, state=state)
            heartbeat.raise_if_lost()
            _set_status(
                task_id, worker_id, lease_version,
                result["status"],
                error="；".join(result["warnings"]) or None,
            )
            return {"task_id": task_id, **result}
    except TaskLeaseLostError:
        raise
    except Exception as exc:
        try:
            session = SessionLocal()
            try:
                events = read_events(session, task_id)
                state = rebuild_state(events)
            finally:
                session.close()
            active_stage = _active_stage_for_failure(state)
            if active_stage:
                _record_stage(
                    task_id, worker_id, lease_version,
                    active_stage, "stage_failed",
                    {"error": type(exc).__name__},
                )
        except TaskLeaseLostError:
            pass
        except Exception:
            # 保留原始阶段异常；日志损坏等情况不覆盖根因。
            pass
        try:
            _set_status(
                task_id, worker_id, lease_version,
                "failed", error=type(exc).__name__,
            )
        except TaskLeaseLostError:
            pass
        raise


def resume_market_refresh(task_id):
    """Atomically claim a stale/interrupted parent and replay from its event log."""
    worker_id, lease_version = _claim_parent(task_id)
    session = SessionLocal()
    try:
        with session.begin():
            validate_task_lease(
                session, task_id, worker_id, lease_version,
                allowed_statuses=("resuming",),
            )
            # A process can die after stage_started but before stage_finished
            # or stage_failed is committed. Close those abandoned attempts
            # under the newly claimed lease before replay; otherwise the
            # event reducer correctly rejects a second start of the same stage.
            events = read_events(session, task_id)
            state = rebuild_state(events)
            for stage, status in state["stage_status"].items():
                if status == "running":
                    append_event(
                        session,
                        task_id,
                        "stage_failed",
                        {
                            "stage": stage,
                            "error": "previous worker interrupted before stage completion",
                        },
                        level="WARNING",
                    )
            append_event(
                session, task_id, "parent_status",
                {"status": "resuming", "worker_id": worker_id},
            )
    finally:
        session.close()
    # The replay engine validates every durable child link and reuses its
    # original task ID; it never infers or recreates a linked group.
    return run_market_refresh(task_id, worker_id, lease_version)


def _redact_market_refresh_error_fields(value):
    """Remove raw provider/SQL exception text from user-facing task details."""
    if isinstance(value, dict):
        sanitized = {}
        has_error = False
        for key, item in value.items():
            if key in {"error", "message", "error_message", "traceback", "raw_provider_response"}:
                has_error = has_error or item is not None
                continue
            sanitized[key] = _redact_market_refresh_error_fields(item)
        if has_error:
            sanitized["has_error"] = True
        return sanitized
    if isinstance(value, list):
        return [_redact_market_refresh_error_fields(item) for item in value]
    return value


def get_market_refresh_detail(task_id, *, event_limit=None):
    """Return parent metadata, reconstructed state, and bounded ordered events."""
    if event_limit is not None:
        if isinstance(event_limit, bool) or not isinstance(event_limit, int) or event_limit < 1:
            raise ValueError("event_limit must be a positive integer")
    session = SessionLocal()
    try:
        task = session.get(CollectTask, task_id)
        if task is None or task.task_type != PARENT_TASK_TYPE:
            return None
        if event_limit is None:
            events = read_events(session, task_id)
            event_count = len(events)
            state = rebuild_state(events)
        else:
            recent_events = deque(maxlen=event_limit)
            event_count = 0

            def track_events():
                nonlocal event_count
                for event in iter_events(session, task_id):
                    event_count += 1
                    recent_events.append(event)
                    yield event

            state = rebuild_state(track_events())
            events = list(recent_events)

        safe_events = [
            _redact_market_refresh_error_fields(event)
            for event in events
        ]

        has_error = bool(task.error_message) or state.get("last_error") is not None
        safe_state = _redact_market_refresh_error_fields(state)
        safe_state["last_error"] = None
        return {
            "task_id": task.id,
            "status": task.status,
            "worker_id": task.worker_id,
            "lease_version": task.lease_version,
            "created_at": task.created_at,
            "started_at": task.started_at,
            "finished_at": task.finished_at,
            "has_error": has_error,
            "error_message": "error details redacted" if has_error else None,
            "state": safe_state,
            "event_count": event_count,
            "events_returned": len(safe_events),
            "events_truncated": len(safe_events) < event_count,
            "events": safe_events,
        }
    finally:
        session.close()
