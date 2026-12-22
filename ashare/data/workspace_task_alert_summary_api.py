"""Owner-scoped workspace task and alert summary backed by persisted records."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import inspect, text

from ashare.database import CollectTask, SessionLocal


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
                            "trade_date": row["trade_date"].isoformat() if row["trade_date"] else None,
                            "observed_price": str(row["observed_price"]),
                            "target_price": str(row["target_price"]),
                            "is_read": bool(row["is_read"]),
                            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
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
                    "scope": "global collect_tasks are visible to admins only; training and backtest job registries are not represented by this source",
                    "status_counts": status_counts,
                    "failed": [task_payload(task) for task in failed_tasks],
                    "active": [task_payload(task) for task in active_tasks],
                    "recent_completed": [task_payload(task) for task in recent_completed],
                },
                "alerts": alerts,
                "note": "任务摘要只覆盖 collect_tasks 中真实持久化的采集任务；训练/回测任务须从各自任务注册表接入。预警仅查询当前登录用户的持久化事件；缺少事件表时明确返回不可用。",
            }
        finally:
            session.close()

    return router
