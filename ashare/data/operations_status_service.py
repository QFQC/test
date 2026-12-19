"""Read-only operational summaries for durable market refresh parent tasks."""
from sqlalchemy import func
from datetime import timedelta
from ashare.database import CollectTask, now_shanghai_naive
from ashare.data.task_lease import TASK_LEASE_STALE_SECONDS


def summarize_refresh_operations(session, *, recent_limit=10):
    """Return bounded status counts and recent refresh task metadata."""
    if isinstance(recent_limit, bool) or not isinstance(recent_limit, int) or not 1 <= recent_limit <= 50:
        raise ValueError("recent_limit must be between 1 and 50")
    rows = (
        session.query(CollectTask.status, func.count(CollectTask.id))
        .filter(CollectTask.task_type == "market_refresh")
        .group_by(CollectTask.status)
        .all()
    )
    counts = {str(status): int(count) for status, count in rows}
    recent = (
        session.query(CollectTask)
        .filter(CollectTask.task_type == "market_refresh")
        .order_by(CollectTask.id.desc())
        .limit(recent_limit)
        .all()
    )
    active_without_heartbeat_count = (
        session.query(func.count(CollectTask.id))
        .filter(
            CollectTask.task_type == "market_refresh",
            CollectTask.status.in_(("running", "resuming")),
            CollectTask.heartbeat_at.is_(None),
        )
        .scalar()
    )
    stale_heartbeat_before = (
        now_shanghai_naive() - timedelta(seconds=TASK_LEASE_STALE_SECONDS)
    )
    active_stale_heartbeat_count = (
        session.query(func.count(CollectTask.id))
        .filter(
            CollectTask.task_type == "market_refresh",
            CollectTask.status.in_(("running", "resuming")),
            CollectTask.heartbeat_at.is_not(None),
            CollectTask.heartbeat_at <= stale_heartbeat_before,
        )
        .scalar()
    )
    last_successful_at = (
        session.query(func.max(CollectTask.finished_at))
        .filter(
            CollectTask.task_type == "market_refresh",
            CollectTask.status == "completed",
        )
        .scalar()
    )
    return {
        "last_successful_at": (
            last_successful_at.isoformat() if last_successful_at else None
        ),
        "task_type": "market_refresh",
        "status_counts": counts,
        "total_tasks": sum(counts.values()),
        "active_without_heartbeat_count": int(active_without_heartbeat_count or 0),
        "active_stale_heartbeat_count": int(active_stale_heartbeat_count or 0),
        "recent_limit": recent_limit,
        "recent": [
            {
                "task_id": task.id,
                "status": task.status,
                "total_count": int(task.total_count or 0),
                "success_count": int(task.success_count or 0),
                "failed_count": int(task.failed_count or 0),
                "last_code": task.last_code,
                "started_at": task.started_at.isoformat() if task.started_at else None,
                "finished_at": task.finished_at.isoformat() if task.finished_at else None,
                "heartbeat_at": task.heartbeat_at.isoformat() if task.heartbeat_at else None,
                "lease_version": int(task.lease_version or 0),
                "has_error": bool(task.error_message),
            }
            for task in recent
        ],
    }
