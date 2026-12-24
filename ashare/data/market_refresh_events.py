"""Market refresh parent-task event journal.

Events are stored in CollectLog.message as versioned JSON.  The caller owns
the SQLAlchemy transaction and must validate the parent lease in that same
transaction before calling append_event().
"""
import json
import re
from datetime import date, datetime, timezone

from sqlalchemy import func, select

from ashare.database import CollectLog

EVENT_SCHEMA_VERSION = 1
EVENT_SOURCE = "market_refresh"


class MarketRefreshEventError(RuntimeError):
    """The persisted parent-task event stream is invalid."""


def _decode(message):
    try:
        value = json.loads(message)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    schema_version = value.get("event_schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version != EVENT_SCHEMA_VERSION:
        return None
    if not isinstance(value.get("event_type"), str) or not value["event_type"]:
        return None
    sequence = value.get("sequence")
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
        return None
    created_at = value.get("created_at")
    if not isinstance(created_at, str) or not created_at:
        return None
    try:
        timestamp = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Journal timestamps are generated in UTC. Reject naive timestamps so
    # replay ordering and diagnostics never depend on the host's local zone.
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return None
    if not isinstance(value.get("payload"), dict):
        return None
    return value


def iter_events(session, task_id, *, batch_size=256):
    """Yield a validated journal in database order with a bounded ORM batch."""
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")

    result = session.scalars(
        select(CollectLog)
        .where(
            CollectLog.task_id == task_id,
            CollectLog.source == EVENT_SOURCE,
        )
        .order_by(CollectLog.id)
    ).yield_per(batch_size)

    for expected, log in enumerate(result, start=1):
        event = _decode(log.message)
        if event is None:
            raise MarketRefreshEventError(
                f"父任务事件格式无效：log_id={log.id}"
            )
        if event["sequence"] != expected:
            raise MarketRefreshEventError(
                f"父任务事件序号不连续：期望 {expected}，"
                f"实际 {event['sequence']}"
            )
        yield event


def read_events(session, task_id):
    """Read the complete validated journal when callers need a materialized list."""
    return list(iter_events(session, task_id))


def append_event(
    session,
    task_id,
    event_type,
    payload=None,
    level="INFO",
):
    """Append one event. Must be called inside caller's transaction."""
    if not event_type or not isinstance(event_type, str):
        raise ValueError("event_type 必须是非空字符串")
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("event payload 必须是字典")

    # The complete journal is validated when a worker claims/loads the
    # parent state. Appends happen under that parent's lease, so one writer
    # owns the stream. Avoid replaying every historical event for each child
    # callback (which made a long refresh approach quadratic read work).
    latest = session.scalars(
        select(CollectLog)
        .where(
            CollectLog.task_id == task_id,
            CollectLog.source == EVENT_SOURCE,
        )
        .order_by(CollectLog.id.desc())
        .limit(1)
    ).first()
    if latest is None:
        sequence = 1
    else:
        latest_event = _decode(latest.message)
        if latest_event is None:
            raise MarketRefreshEventError(
                f"父任务最新事件格式无效：log_id={latest.id}"
            )
        event_count = session.scalar(
            select(func.count(CollectLog.id)).where(
                CollectLog.task_id == task_id,
                CollectLog.source == EVENT_SOURCE,
            )
        )
        if latest_event["sequence"] != event_count:
            raise MarketRefreshEventError(
                "父任务事件序号不连续："
                f"事件数 {event_count}，最新序号 {latest_event['sequence']}"
            )
        sequence = latest_event["sequence"] + 1
    event = {
        "event_schema_version": EVENT_SCHEMA_VERSION,
        "sequence": sequence,
        "event_type": event_type,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "payload": payload or {},
    }
    message = json.dumps(
        event,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    session.add(
        CollectLog(
            task_id=task_id,
            level=level,
            source=EVENT_SOURCE,
            code=None,
            message=message,
        )
    )
    session.flush()
    return event


def rebuild_state(events):
    """Rebuild the durable state from the journal; never infer child tasks."""
    state = {
        "status": "pending",
        "stage": None,
        "options": None,
        "plan": None,
        "child_tasks": [],
        "child_task_records": [],
        "stage_results": {},
        "stage_status": {},
        "finished_stages": [],
        "started_stages": [],
        "last_error": None,
    }

    known_stages = {
        "stock_basic", "trade_calendar", "daily_bars",
        "valuation_snapshot", "data_quality", "market_integrity", "finalize",
    }
    known_events = {
        "created", "stage_started", "stage_finished", "stage_failed",
        "plan_created", "child_task_created", "parent_status",
    }
    known_statuses = {
        "pending", "running", "resuming", "completed",
        "partial", "failed", "interrupted",
    }
    created_seen = False
    plan_seen = False
    child_ids = set()
    group_indexes = set()
    active_stages = set()

    for event in events:
        if state["status"] == "completed":
            raise MarketRefreshEventError("已完成的父任务事件流不可继续追加事件")
        if not isinstance(event, dict):
            raise MarketRefreshEventError("父任务事件必须是字典")
        kind = event.get("event_type")
        payload = event.get("payload")
        if kind not in known_events:
            raise MarketRefreshEventError(f"父任务事件类型未知：{kind!r}")
        if not isinstance(payload, dict):
            raise MarketRefreshEventError("父任务事件 payload 必须是字典")
        if not created_seen and kind != "created":
            raise MarketRefreshEventError("父任务事件流必须以 created 事件开始")

        if kind == "created":
            options = payload.get("options")
            if created_seen or not isinstance(options, dict):
                raise MarketRefreshEventError("父任务 created 事件重复或缺少有效 options")
            created_seen = True
            state["options"] = options
        elif kind in ("stage_started", "stage_finished", "stage_failed"):
            stage = payload.get("stage")
            if stage not in known_stages:
                raise MarketRefreshEventError(f"父任务事件包含未知阶段：{stage!r}")
            if kind == "stage_started":
                if stage in active_stages:
                    raise MarketRefreshEventError(f"阶段尚未结束却再次启动：{stage}")
                stage_order = (
                    "stock_basic", "trade_calendar", "daily_bars",
                    "valuation_snapshot", "data_quality", "market_integrity", "finalize",
                )
                stage_position = stage_order.index(stage)
                for downstream_stage in stage_order[stage_position + 1:]:
                    if downstream_stage in state["finished_stages"]:
                        state["finished_stages"].remove(downstream_stage)
                    state["stage_results"].pop(downstream_stage, None)
                    state["stage_status"].pop(downstream_stage, None)
                active_stages.add(stage)
                state["stage"] = stage
                state["stage_status"][stage] = "running"
                if stage not in state["started_stages"]:
                    state["started_stages"].append(stage)
                state["status"] = "running"
            elif kind == "stage_finished":
                if not isinstance(payload.get("result"), dict):
                    raise MarketRefreshEventError(f"阶段完成事件缺少有效 result：{stage}")
                if stage not in active_stages:
                    raise MarketRefreshEventError(f"阶段未启动却收到完成事件：{stage}")
                active_stages.remove(stage)
                state["stage"] = stage
                state["stage_status"][stage] = "completed"
                if stage not in state["finished_stages"]:
                    state["finished_stages"].append(stage)
                state["stage_results"][stage] = payload.get("result")
                state["last_error"] = None
            else:
                if stage not in active_stages:
                    raise MarketRefreshEventError(f"阶段未启动却收到失败事件：{stage}")
                active_stages.remove(stage)
                state["stage"] = stage
                state["stage_status"][stage] = "failed"
                state["last_error"] = payload.get("error")
                if "result" in payload:
                    if not isinstance(payload["result"], dict):
                        raise MarketRefreshEventError(
                            f"阶段失败事件 result 格式无效：{stage}"
                        )
                    state["stage_results"][stage] = payload["result"]
        elif kind == "plan_created":
            if plan_seen:
                raise MarketRefreshEventError("父任务日线计划事件重复")
            if state["stage_status"].get("daily_bars") != "running":
                raise MarketRefreshEventError("日线计划必须在 daily_bars 阶段启动后创建")
            plan_seen = True
            plan = payload.get("plan")
            if not isinstance(plan, dict) or not isinstance(plan.get("groups"), list):
                raise MarketRefreshEventError("日线计划事件格式无效")
            adjust_type = plan.get("adjust_type", "qfq")
            if adjust_type not in ("qfq", "hfq", "none"):
                raise MarketRefreshEventError("日线计划复权口径无效")
            for index, group in enumerate(plan["groups"], start=1):
                if (
                    not isinstance(group, dict)
                    or not isinstance(group.get("codes"), list)
                    or not group["codes"]
                    or any(
                        not isinstance(code, str) or not code or code != code.strip()
                        for code in group["codes"]
                    )
                    or len(group["codes"]) != len(set(group["codes"]))
                    or not isinstance(group.get("start_date"), str)
                    or not isinstance(group.get("end_date"), str)
                ):
                    raise MarketRefreshEventError(f"日线计划分组格式无效：group_index={index}")
                try:
                    start = date.fromisoformat(group["start_date"])
                    end = date.fromisoformat(group["end_date"])
                except ValueError as exc:
                    date_values = (group["start_date"], group["end_date"])
                    noncanonical = any(
                        isinstance(value, str)
                        and re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", value)
                        and len(value.split("-")[-1]) != 2
                        for value in date_values
                    )
                    message = (
                        "日线计划分组日期必须使用标准 ISO 格式"
                        if noncanonical
                        else "日线计划分组日期无效"
                    )
                    raise MarketRefreshEventError(f"{message}：group_index={index}") from exc
                if (
                    start.isoformat() != group["start_date"]
                    or end.isoformat() != group["end_date"]
                ):
                    raise MarketRefreshEventError(
                        f"日线计划分组日期必须使用标准 ISO 格式：group_index={index}"
                    )
                if start > end:
                    raise MarketRefreshEventError(f"日线计划分组日期范围颠倒：group_index={index}")
            if state["plan"] is not None and state["plan"] != plan:
                raise MarketRefreshEventError("父任务事件中存在互相冲突的日线计划")
            state["plan"] = plan
        elif kind == "child_task_created":
            if not plan_seen or state["plan"] is None:
                raise MarketRefreshEventError("创建日线子任务前必须先持久化计划")
            child_id = payload.get("child_task_id")
            group_index = payload.get("group_index")
            if (
                isinstance(child_id, bool) or not isinstance(child_id, int) or child_id < 1
                or isinstance(group_index, bool) or not isinstance(group_index, int) or group_index < 1
            ):
                raise MarketRefreshEventError("子任务关联事件缺少有效 child_task_id/group_index")
            if child_id in child_ids:
                raise MarketRefreshEventError(f"父任务重复关联子任务：{child_id}")
            if group_index in group_indexes:
                raise MarketRefreshEventError(f"父任务分组重复创建子任务：group_index={group_index}")
            codes = payload.get("codes")
            if (
                not isinstance(codes, list)
                or not codes
                or any(
                    not isinstance(code, str) or not code or code != code.strip()
                    for code in codes
                )
                or len(codes) != len(set(codes))
            ):
                raise MarketRefreshEventError(f"子任务关联事件缺少有效 codes：{child_id}")
            plan_groups = state["plan"].get("groups")
            if group_index > len(plan_groups):
                raise MarketRefreshEventError(
                    f"子任务关联事件 group_index 超出持久化计划范围：{group_index}"
                )
            planned_group = plan_groups[group_index - 1]
            for field in ("start_date", "end_date"):
                if not isinstance(payload.get(field), str):
                    raise MarketRefreshEventError(f"子任务关联事件缺少有效 {field}：{child_id}")
                try:
                    parsed_date = date.fromisoformat(payload[field])
                except ValueError as exc:
                    date_value = payload[field]
                    if (
                        re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", date_value)
                        and len(date_value.split("-")[-1]) != 2
                    ):
                        raise MarketRefreshEventError(
                            f"子任务关联事件日期必须使用标准 ISO 格式：{child_id}"
                        ) from exc
                    raise MarketRefreshEventError(f"子任务关联事件日期无效：{child_id}") from exc
                if parsed_date.isoformat() != payload[field]:
                    raise MarketRefreshEventError(
                        f"子任务关联事件日期必须使用标准 ISO 格式：{child_id}"
                    )
            if (
                codes != planned_group["codes"]
                or payload.get("start_date") != planned_group["start_date"]
                or payload.get("end_date") != planned_group["end_date"]
            ):
                raise MarketRefreshEventError(
                    f"子任务关联信息与持久化计划不一致：group_index={group_index}"
                )
            child_ids.add(child_id)
            group_indexes.add(group_index)
            state["child_tasks"].append(child_id)
            state["child_task_records"].append({
                "child_task_id": child_id,
                "group_index": group_index,
                "start_date": payload.get("start_date"),
                "end_date": payload.get("end_date"),
                "codes": payload["codes"],
            })
        elif kind == "parent_status":
            status = payload.get("status")
            if status not in known_statuses:
                raise MarketRefreshEventError(f"父任务状态事件包含未知状态：{status!r}")
            if (
                status in {"completed", "partial", "failed", "interrupted"}
                and active_stages
            ):
                raise MarketRefreshEventError(
                    "父任务进入终态时仍有未结束阶段："
                    + ", ".join(sorted(active_stages))
                )
            state["status"] = status
    if not created_seen:
        raise MarketRefreshEventError("父任务事件流缺少 created 事件")

    if state["plan"] is not None:
        group_count = len(state["plan"]["groups"])
        for record in state["child_task_records"]:
            if record["group_index"] > group_count:
                raise MarketRefreshEventError(
                    f"子任务分组索引超出计划范围：{record['group_index']}"
                )
            group = state["plan"]["groups"][record["group_index"] - 1]
            if (
                record["start_date"] != group.get("start_date")
                or record["end_date"] != group.get("end_date")
                or record["codes"] != group.get("codes")
            ):
                raise MarketRefreshEventError(
                    f"子任务与持久化计划不匹配：task_id={record['child_task_id']}"
                )
    return state
