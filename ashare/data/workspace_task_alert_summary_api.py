"""Owner-scoped workspace task and alert summary backed by persisted records."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from math import isfinite
import os
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy import inspect, text

from ashare.database import CollectTask, SessionLocal, now_shanghai_naive


def _backtest_task_summary(task_store_dir: str, limit: int) -> dict:
    """Read the existing backtest registry without creating or changing files."""
    root = Path(task_store_dir).expanduser()
    runs_dir = root / "runs"
    unavailable = {
        "status": "unavailable", "reason": "backtest_task_registry_unavailable",
        "status_counts": {}, "failed": [], "active": [], "recent_completed": [],
    }
    if not root.is_dir() or not runs_dir.is_dir():
        return unavailable
    try:
        from ashare.backtest.run_registry import BacktestRunRegistry

        # Bypass __init__: its normal constructor creates registry directories.
        # A dashboard GET must remain strictly read-only, including when the
        # configured store is missing a subdirectory.
        registry = object.__new__(BacktestRunRegistry)
        registry.root = root.resolve()
        registry.runs_dir = runs_dir.resolve()
        records = registry.list_runs()
        counts = {}
        for record in records:
            status = record.get("status")
            if not isinstance(status, str) or not status:
                raise ValueError("invalid backtest task status")
            counts[status] = counts.get(status, 0) + 1

        def payload(record):
            result = record.get("result")
            result = result if isinstance(result, dict) else {}
            trade_count = result.get("trade_count")
            if trade_count is not None and (
                isinstance(trade_count, bool) or not isinstance(trade_count, int)
                or trade_count < 0
            ):
                raise ValueError("invalid backtest trade count")
            for metric_name in ("total_return", "max_drawdown"):
                metric = result.get(metric_name)
                if metric is not None:
                    try:
                        if isinstance(metric, bool) or not isfinite(float(metric)):
                            raise ValueError("invalid backtest metric")
                    except (TypeError, ValueError, OverflowError):
                        raise ValueError("invalid backtest metric")
            return {
                "task_id": record["run_id"],
                "task_type": "backtest",
                "status": record["status"],
                "strategy_name": (result.get("strategy_name")
                                  or (record.get("config") or {}).get("strategy_name")),
                "start_date": result.get("start_date"),
                "end_date": result.get("end_date"),
                "created_at": record.get("created_at"),
                "started_at": record.get("started_at"),
                "finished_at": record.get("finished_at"),
                "trade_count": result.get("trade_count"),
                "total_return": result.get("total_return"),
                "max_drawdown": result.get("max_drawdown"),
                "has_error": bool(record.get("error")),
            }

        failed = [payload(row) for row in records if row["status"] == "failed"][:limit]
        active = [payload(row) for row in records if row["status"] == "running"][:limit]
        completed = [payload(row) for row in records if row["status"] == "completed"][:limit]
        return {
            "status": "available", "reason": None, "status_counts": counts,
            "failed": failed, "active": active, "recent_completed": completed,
        }
    except (OSError, ValueError, TypeError, KeyError):
        # Do not return partial counts when any registry record is malformed.
        return unavailable
    except Exception:
        # Registry integrity failures (including manifest digest mismatches)
        # make the dashboard view unavailable rather than partially trustworthy.
        return unavailable


def _validated_training_status_counts(rows) -> dict:
    """Validate persisted grouped counts before exposing dashboard aggregates."""
    allowed_statuses = {"failed", "running", "succeeded"}
    counts = {}
    for row in rows:
        status = row["status"]
        count = row["n"]
        if (not isinstance(status, str) or status not in allowed_statuses
                or type(count) is not int or count < 0 or status in counts):
            raise ValueError("invalid stock-pool training status count")
        counts[status] = count
    return counts



def _iso_value(value):
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return value
        return parsed.isoformat() if " " in value else value
    return str(value)

def _training_task_is_stale(*, status: str, heartbeat_at, now: datetime | None = None) -> bool:
    """Flag stale liveness evidence without mutating persisted task state."""
    if status != "running":
        return False
    if heartbeat_at is None:
        return True
    if isinstance(heartbeat_at, str):
        try:
            heartbeat_at = datetime.fromisoformat(heartbeat_at)
        except ValueError:
            return True
    if not isinstance(heartbeat_at, datetime):
        return True
    current = now or now_shanghai_naive()
    # Mixed naive/aware timestamps are invalid liveness evidence. Treat the
    # heartbeat as stale instead of letting a timezone mismatch break the API.
    if (current.tzinfo is None) != (heartbeat_at.tzinfo is None):
        return True
    age_seconds = (current - heartbeat_at).total_seconds()
    # A timestamp materially ahead of the API clock is invalid liveness evidence.
    return age_seconds > 90 or age_seconds < -30


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/workspace/task-alert-summary", tags=["workspace"])
    def task_alert_summary(user: dict = Depends(current_user_dependency), limit: int = 8):
        limit = max(1, min(int(limit), 20))
        session = SessionLocal()
        try:
            # collect_tasks is a global operational registry, not owner-scoped.
            # Expose it only to active authenticated admins; ordinary users still
            # receive their own alert summary below.
            is_admin = user.get("role") == "admin"
            if is_admin:
                status_rows = session.query(CollectTask.status).all()
                status_counts = {}
                for (status,) in status_rows:
                    key = str(status or "unknown")
                    status_counts[key] = status_counts.get(key, 0) + 1
                failed_tasks = (
                    session.query(CollectTask)
                    .filter(CollectTask.status.in_(("failed", "error")))
                    .order_by(CollectTask.id.desc()).limit(limit).all()
                )
                recent_completed = (
                    session.query(CollectTask)
                    .filter(CollectTask.status == "completed")
                    .order_by(CollectTask.finished_at.desc(), CollectTask.id.desc())
                    .limit(limit).all()
                )
                active_tasks = (
                    session.query(CollectTask)
                    .filter(CollectTask.status.in_(("pending", "running", "resuming")))
                    .order_by(CollectTask.id.desc()).limit(limit).all()
                )
            else:
                status_counts = {}
                failed_tasks = []
                recent_completed = []
                active_tasks = []

            backtests = {
                "status": "unavailable",
                "reason": "admin_role_required" if not is_admin else "backtest_task_storage_not_configured",
                "status_counts": {}, "failed": [], "active": [], "recent_completed": [],
            }
            task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
            if is_admin and task_store_dir:
                backtests = _backtest_task_summary(task_store_dir, limit)

            # Training tasks are owner-scoped and may be unavailable until the
            # corresponding migration is installed. Never expose another user's
            # task rows, and never infer a task registry from transient process state.
            training = {
                "status": "unavailable", "reason": "training_task_table_unavailable",
                "status_counts": {}, "failed": [], "active": [], "recent_completed": [],
            }
            if inspect(session.get_bind()).has_table("stock_pool_training_tasks"):
                # Fetch each task state independently. A single global LIMIT can
                # otherwise let a burst of running tasks hide older failures or
                # completed runs from the dashboard's separate status sections.
                def fetch_training_rows(status):
                    return session.execute(text("""
                        SELECT id, status, source, stock_pool_id, start_date, end_date,
                               created_at, started_at, finished_at, heartbeat_at, error_code
                        FROM stock_pool_training_tasks
                        WHERE owner_id=:owner AND status=:status
                        ORDER BY created_at DESC, id DESC
                        LIMIT :limit
                    """), {
                        "owner": str(user["id"]), "status": status, "limit": limit,
                    }).mappings().all()

                failed_rows = fetch_training_rows("failed")
                active_rows = fetch_training_rows("running")
                completed_rows = fetch_training_rows("succeeded")
                counts = session.execute(text("""
                    SELECT status, COUNT(*) AS n
                    FROM stock_pool_training_tasks WHERE owner_id=:owner
                    GROUP BY status
                """), {"owner": str(user["id"])}).mappings().all()
                try:
                    count_map = _validated_training_status_counts(counts)
                    training_counts_invalid = False
                except (KeyError, TypeError, ValueError):
                    count_map = {}
                    training_counts_invalid = True

                def training_payload(row):
                    return {
                        "task_id": row["id"], "task_type": "stock_pool_training",
                        "source": row["source"], "stock_pool_id": row["stock_pool_id"],
                        "status": row["status"],
                        "start_date": _iso_value(row["start_date"]),
                        "end_date": _iso_value(row["end_date"]),
                        "created_at": _iso_value(row["created_at"]),
                        "started_at": _iso_value(row["started_at"]),
                        "finished_at": _iso_value(row["finished_at"]),
                        "heartbeat_at": _iso_value(row["heartbeat_at"]),
                        "is_stale": _training_task_is_stale(
                            status=row["status"], heartbeat_at=row["heartbeat_at"],
                        ),
                        "has_error": bool(row["error_code"]),
                    }
                training = {
                    "status": "available", "reason": None, "status_counts": count_map,
                    "failed": [training_payload(row) for row in failed_rows],
                    "active": [training_payload(row) for row in active_rows],
                    "recent_completed": [training_payload(row) for row in completed_rows],
                }
                if training_counts_invalid:
                    training = {
                        "status": "unavailable", "reason": "training_task_counts_invalid",
                        "status_counts": {}, "failed": [], "active": [],
                        "recent_completed": [],
                    }

            alerts = {
                "status": "unavailable",
                "unread_count": None,
                "recent": [],
                "reason": "alert_event_table_unavailable",
            }
            if inspect(session.get_bind()).has_table("stock_price_alert_events"):
                rows = session.execute(text("""
                    SELECT id,code,trade_date,observed_price,target_price,
                           is_read,created_at
                    FROM stock_price_alert_events
                    WHERE owner_id=:owner
                    ORDER BY created_at DESC,id DESC
                    LIMIT :limit
                """), {"owner": str(user["id"]), "limit": limit}).mappings().all()
                invalid_read_flags = session.execute(text("""
                    SELECT COUNT(*) FROM stock_price_alert_events
                    WHERE owner_id=:owner AND (is_read IS NULL OR is_read NOT IN (0,1))
                """), {"owner": str(user["id"])}).scalar_one()
                valid_rows = True
                for row in rows:
                    try:
                        observed = Decimal(str(row["observed_price"]))
                        target = Decimal(str(row["target_price"]))
                    except Exception:
                        valid_rows = False
                        break
                    if (
                        type(row["is_read"]) is not int or row["is_read"] not in (0, 1)
                        or not isinstance(row["code"], str) or not row["code"].strip()
                        or not observed.is_finite() or observed <= 0
                        or not target.is_finite() or target <= 0
                    ):
                        valid_rows = False
                        break
                if invalid_read_flags or not valid_rows:
                    alerts["reason"] = "alert_event_data_invalid"
                else:
                    unread = session.execute(text("""
                        SELECT COUNT(*) FROM stock_price_alert_events
                        WHERE owner_id=:owner AND is_read=0
                    """), {"owner": str(user["id"])}).scalar_one()
                    alerts = {
                        "status": "available",
                        "unread_count": int(unread or 0),
                        "recent": [
                            {
                                "event_id": row["id"], "code": row["code"],
                                "trade_date": _iso_value(row["trade_date"]),
                                "observed_price": str(row["observed_price"]),
                                "target_price": str(row["target_price"]),
                                "is_read": row["is_read"] == 1,
                                "created_at": _iso_value(row["created_at"]),
                            }
                            for row in rows
                        ],
                        "reason": None,
                    }

            def task_payload(task):
                return {
                    "task_id": task.id, "task_type": task.task_type,
                    "source": task.source, "status": task.status,
                    "total_count": int(task.total_count or 0),
                    "success_count": int(task.success_count or 0),
                    "failed_count": int(task.failed_count or 0),
                    "started_at": task.started_at.isoformat() if task.started_at else None,
                    "finished_at": task.finished_at.isoformat() if task.finished_at else None,
                    "has_error": bool(task.error_message),
                }

            return {
                "tasks": {
                    "status": "available" if is_admin else "unavailable",
                    "reason": None if is_admin else "admin_role_required",
                    "scope": "collect_tasks and backtest tasks are admin-only; training tasks are owner-scoped; training and backtest visibility is role-scoped",
                    "backtests": backtests,
                    "status_counts": status_counts,
                    "failed": [task_payload(task) for task in failed_tasks],
                    "active": [task_payload(task) for task in active_tasks],
                    "recent_completed": [task_payload(task) for task in recent_completed],
                },
                "training": training,
                "alerts": alerts,
                "note": "采集任务仅管理员可见；股票池训练任务按 owner_id 隔离；回测任务注册表仅管理员可见；预警仅查询当前用户事件，缺表时明确返回不可用。",
            }
        finally:
            session.close()

    return router
