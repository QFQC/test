"""Single-instance scheduler for daily market refresh and stale-task recovery."""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import signal
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener
from datetime import timedelta
from zoneinfo import ZoneInfo

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MISSED
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ashare.config import PROJECT_ROOT
from ashare.database import assert_schema_migrated, now_shanghai_naive
from ashare.observability import configure_logging


TZ = ZoneInfo("Asia/Shanghai")
logger = configure_logging("stock1.scheduler")


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _bounded_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _send_alert(event_name: str, message: str, details: dict | None = None) -> bool:
    """Send a bounded, secret-safe JSON alert to an optional HTTPS webhook."""
    endpoint = os.getenv("STOCK1_ALERT_WEBHOOK_URL", "").strip()
    if not endpoint:
        logger.warning(
            "alert_not_configured",
            extra={"alert_event": event_name},
        )
        return False

    try:
        parsed = urlsplit(endpoint)
        valid_endpoint = (
            parsed.scheme == "https" and bool(parsed.hostname)
            and parsed.username is None and parsed.password is None
            and not parsed.fragment
        )
    except ValueError:
        valid_endpoint = False
    if not valid_endpoint:
        logger.error(
            "alert_configuration_invalid",
            extra={"alert_event": event_name},
        )
        return False

    try:
        timeout = _bounded_float(
            "STOCK1_ALERT_TIMEOUT_SECONDS", 5.0, 1.0, 15.0
        )
    except ValueError:
        logger.error(
            "alert_configuration_invalid",
            extra={"alert_event": event_name},
        )
        return False
    payload = json.dumps({
        "source": "stock1",
        "severity": "error",
        "event": event_name,
        "message": message,
        "details": details or {},
        "timestamp": now_shanghai_naive().isoformat(),
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    class _NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, new_url):
            return None

    try:
        opener = build_opener(HTTPSHandler(), _NoRedirect)
        with opener.open(request, timeout=timeout) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError("webhook returned a non-success status")
        logger.info(
            "alert_delivered",
            extra={"alert_event": event_name},
        )
        return True
    except Exception as exc:
        # Never log the endpoint, response body, or exception text: webhook
        # URLs commonly contain credentials or opaque routing tokens.
        logger.error(
            "alert_delivery_failed",
            extra={
                "alert_event": event_name,
                "exception": type(exc).__name__,
            },
        )
        return False




def run_market_refresh_job() -> dict:
    """Create and execute one incremental full-market refresh parent task."""
    assert_schema_migrated()
    from ashare.data.market_refresh_service import (
        create_market_refresh,
        run_market_refresh,
    )

    today = now_shanghai_naive().date()
    options = {
        "scope": "all",
        "mode": "incremental",
        "active_only": True,
        "calendar_start_date": os.getenv(
            "STOCK1_CALENDAR_START_DATE", "2020-01-01"
        ),
        "calendar_end_date": today.isoformat(),
        # The calendar stage runs before planning and will resolve this to
        # today on trading sessions, or the latest prior session on holidays.
        "include_current_trade_day": True,
    }
    created = create_market_refresh(options)
    result = run_market_refresh(
        created["task_id"],
        created["worker_id"],
        created["lease_version"],
    )
    logger.info(
        "market_refresh_finished",
        extra={
            "task_id": created["task_id"],
            "status": result.get("status"),
            "success_count": result.get("success_count"),
            "failed_count": result.get("failed_count"),
        },
    )
    if result.get("status") != "completed":
        warnings = result.get("warnings") or []
        _send_alert(
            "market_refresh_incomplete",
            "行情刷新未完整完成，需检查任务详情和数据质量报告",
            {
                "task_id": created["task_id"],
                "status": result.get("status"),
                "warning_count": len(warnings),
            },
        )
    return result


def _load_stale_refresh_task_ids(after_task_id, stale_before, limit):
    """Load one bounded keyset page of stale refresh IDs."""
    from ashare.database import CollectTask, SessionLocal

    session = SessionLocal()
    try:
        rows = (
            session.query(CollectTask.id)
            .filter(
                CollectTask.id > after_task_id,
                CollectTask.task_type == "market_refresh",
                CollectTask.status.in_(("running", "resuming")),
                (
                    (CollectTask.heartbeat_at.is_(None))
                    | (CollectTask.heartbeat_at <= stale_before)
                ),
            )
            .order_by(CollectTask.id.asc())
            .limit(limit)
            .all()
        )
        return [row[0] for row in rows]
    finally:
        session.close()


def recover_stale_market_refreshes() -> dict:
    """Resume all stale refresh parents in bounded keyset pages.

    Advancing the keyset cursor even when a resume fails prevents the same
    oldest failures from starving later stale tasks on subsequent intervals.
    """
    from ashare.data.market_refresh_service import (
        STALE_SECONDS,
        resume_market_refresh,
    )

    batch_limit = _bounded_int("STOCK1_RECOVERY_BATCH_SIZE", 20, 1, 500)
    stale_before = now_shanghai_naive() - timedelta(seconds=STALE_SECONDS)
    after_task_id = 0
    candidate_count = 0
    batch_count = 0
    resumed = []
    failed = []

    while True:
        task_ids = _load_stale_refresh_task_ids(
            after_task_id, stale_before, batch_limit
        )
        if not task_ids:
            break
        batch_count += 1
        candidate_count += len(task_ids)
        after_task_id = task_ids[-1]

        for task_id in task_ids:
            try:
                result = resume_market_refresh(task_id)
                resumed.append({
                    "task_id": task_id,
                    "status": result.get("status"),
                })
            except Exception as exc:
                exception_type = type(exc).__name__
                failed.append({
                    "task_id": task_id,
                    "exception_type": exception_type,
                })
                logger.error(
                    "market_refresh_recovery_failed",
                    extra={
                        "task_id": task_id,
                        "exception_type": exception_type,
                    },
                )
                _send_alert(
                    "market_refresh_recovery_failed",
                    "市场刷新任务恢复失败",
                    {"task_id": task_id, "exception_type": exception_type},
                )

    summary = {
        "candidate_count": candidate_count,
        "batch_count": batch_count,
        "batch_limit": batch_limit,
        "resumed": resumed,
        "failed": failed,
    }
    logger.info(
        "market_refresh_recovery_finished",
        extra={
            "candidate_count": candidate_count,
            "batch_count": batch_count,
            "success_count": len(resumed),
            "failed_count": len(failed),
        },
    )
    return summary







def _job_listener(event) -> None:
    if event.exception:
        logger.error(
            "scheduled_job_failed",
            extra={
                "job_id": event.job_id,
                "exception": repr(event.exception),
            },
        )
        _send_alert(
            "scheduled_job_failed",
            "定时任务执行失败",
            {"job_id": event.job_id, "exception_type": type(event.exception).__name__},
        )
    else:
        logger.warning(
            "scheduled_job_missed",
            extra={"job_id": event.job_id},
        )
        _send_alert(
            "scheduled_job_missed",
            "定时任务错过计划执行时间",
            {"job_id": event.job_id},
        )


def _acquire_scheduler_lock():
    """Hold an OS-level lock in the shared data volume to prevent duplicate schedulers."""
    lock_path = Path(
        os.getenv(
            "STOCK1_SCHEDULER_LOCK_FILE",
            str(PROJECT_ROOT / "data" / ".scheduler.lock"),
        )
    ).expanduser().resolve()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    stream = lock_path.open("a+b")
    try:
        if os.name != "nt":
            # Lock files can live beside private task/database state; keep
            # their metadata owner-readable/writable only.
            os.fchmod(stream.fileno(), 0o600)
        if os.name == "nt":
            import msvcrt

            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, BlockingIOError) as exc:
        stream.close()
        raise RuntimeError(
            f"Another Stock1 scheduler already holds the lock: {lock_path}"
        ) from exc
    return stream


def _release_scheduler_lock(stream) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        stream.close()


def build_scheduler() -> BlockingScheduler:
    refresh_hour = _bounded_int("STOCK1_SCHEDULER_HOUR", 16, 0, 23)
    refresh_minute = _bounded_int("STOCK1_SCHEDULER_MINUTE", 30, 0, 59)
    recovery_interval = _bounded_int(
        "STOCK1_RECOVERY_INTERVAL_SECONDS", 60, 15, 3600
    )

    scheduler = BlockingScheduler(timezone=TZ)
    scheduler.add_listener(_job_listener, EVENT_JOB_ERROR | EVENT_JOB_MISSED)
    scheduler.add_job(
        run_market_refresh_job,
        CronTrigger(
            day_of_week="mon-fri",
            hour=refresh_hour,
            minute=refresh_minute,
            timezone=TZ,
        ),
        id="daily_market_refresh",
        name="A股日线行情增量刷新",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
        replace_existing=True,
    )
    scheduler.add_job(
        recover_stale_market_refreshes,
        IntervalTrigger(seconds=recovery_interval, timezone=TZ),
        id="recover_stale_market_refreshes",
        name="恢复中断的全市场刷新任务",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=recovery_interval,
        replace_existing=True,
    )
    return scheduler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Stock1 定时任务调度器")
    parser.add_argument(
        "--once",
        choices=("market-refresh",),
        help="立即执行一次指定任务后退出",
    )
    args = parser.parse_args(argv)

    if args.once == "market-refresh":
        # One-shot refresh shares the process lock with the long-running scheduler.
        lock_stream = _acquire_scheduler_lock()
        try:
            try:
                run_market_refresh_job()
            except Exception as exc:
                _send_alert(
                    "one_shot_job_failed",
                    "手动单次运维任务执行失败",
                    {
                        "job_id": args.once,
                        "exception_type": type(exc).__name__,
                    },
                )
                raise
        finally:
            _release_scheduler_lock(lock_stream)
        return 0

    if os.getenv("STOCK1_SCHEDULER_ENABLED", "false").strip().lower() not in {
        "1", "true", "yes", "on"
    }:
        logger.warning("scheduler_disabled", extra={"hint": "Set STOCK1_SCHEDULER_ENABLED=true to enable scheduled jobs."})
        return 0

    assert_schema_migrated()
    lock_stream = _acquire_scheduler_lock()
    try:
        try:
            recover_stale_market_refreshes()
        except Exception as exc:
            logger.error(
                "market_refresh_recovery_startup_failed",
                extra={"exception": f"{type(exc).__name__}: {exc}"},
            )
            _send_alert(
                "market_refresh_recovery_startup_failed",
                "调度器启动时恢复中断任务失败",
                {"exception_type": type(exc).__name__},
            )
        # Scheduler construction and startup logging are inside the lock's
        # finally scope too: invalid environment settings must not leak a
        # process lock when main() is invoked by an operator or test runner.
        scheduler = build_scheduler()
        logger.info(
            "scheduler_started",
            extra={
                "timezone": "Asia/Shanghai",
                "jobs": [job.id for job in scheduler.get_jobs()],
            },
        )
        previous_sigterm_handler = signal.getsignal(signal.SIGTERM)

        def _handle_sigterm(signum, frame):
            logger.info(
                "scheduler_shutdown_requested",
                extra={"signal": signum},
            )
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, _handle_sigterm)
        try:
            try:
                scheduler.start()
            except (KeyboardInterrupt, SystemExit):
                logger.info("scheduler_stopped")
            finally:
                if scheduler.running:
                    # Drain in-flight jobs before releasing the process lock,
                    # including when start() exits with an unexpected exception.
                    scheduler.shutdown(wait=True)
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm_handler)
    finally:
        _release_scheduler_lock(lock_stream)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
