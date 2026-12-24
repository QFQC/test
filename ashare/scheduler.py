"""Single-instance scheduler for daily market-data refresh jobs."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import logging
import math
import os
import signal
import stat
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener
from datetime import timedelta
from zoneinfo import ZoneInfo

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MISSED
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ashare.config import PROJECT_ROOT, get_config_value
from ashare.database import assert_schema_migrated, now_shanghai_naive
from ashare.observability import configure_logging


TZ = ZoneInfo("Asia/Shanghai")
logger = configure_logging("stock1.scheduler")
_ALERT_STATE_LOCK = threading.Lock()
_ALERT_LAST_SENT: dict[str, float] = {}
_ALERT_IN_FLIGHT: set[str] = set()
_ALERT_CACHE_LIMIT = 2048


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
        cooldown = _bounded_int(
            "STOCK1_ALERT_DEDUPE_SECONDS", 300, 30, 86400
        )
    except ValueError:
        logger.error(
            "alert_configuration_invalid",
            extra={"alert_event": event_name},
        )
        return False

    # Dedupe by event and structured details, so repeated recovery failures
    # for one task are suppressed without hiding failures for other tasks.
    key_material = json.dumps(
        {"event": event_name, "details": details or {}},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    ).encode("utf-8")
    alert_key = hashlib.sha256(key_material).hexdigest()
    now_monotonic = time.monotonic()
    with _ALERT_STATE_LOCK:
        expired = [
            key for key, sent_at in _ALERT_LAST_SENT.items()
            if now_monotonic - sent_at >= cooldown
        ]
        for key in expired:
            _ALERT_LAST_SENT.pop(key, None)
        if alert_key in _ALERT_LAST_SENT:
            logger.info(
                "alert_suppressed_duplicate",
                extra={"alert_event": event_name, "reason": "already_delivered"},
            )
            return True
        if alert_key in _ALERT_IN_FLIGHT:
            # Another thread is still attempting delivery. Do not report this
            # call as delivered: the in-flight request may still fail.
            logger.info(
                "alert_suppressed_duplicate",
                extra={"alert_event": event_name, "reason": "delivery_in_flight"},
            )
            return False
        _ALERT_IN_FLIGHT.add(alert_key)

    class _NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, new_url):
            return None

    delivered = False
    try:
        # Keep every operation after reserving the in-flight key inside this
        # try/finally. Serialization, clock and Request construction can fail
        # too; none may leave a permanent in-flight suppression entry.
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
        opener = build_opener(HTTPSHandler(), _NoRedirect)
        with opener.open(request, timeout=timeout) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError("webhook returned a non-success status")
        delivered = True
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
    finally:
        with _ALERT_STATE_LOCK:
            _ALERT_IN_FLIGHT.discard(alert_key)
            if delivered:
                _ALERT_LAST_SENT[alert_key] = time.monotonic()
                while len(_ALERT_LAST_SENT) > _ALERT_CACHE_LIMIT:
                    oldest = min(_ALERT_LAST_SENT, key=_ALERT_LAST_SENT.get)
                    _ALERT_LAST_SENT.pop(oldest, None)


def _database_path() -> Path:
    configured = Path(
        get_config_value("database", "path", default="data/ashare.db")
    ).expanduser()
    if not configured.is_absolute():
        configured = PROJECT_ROOT / configured
    if configured.is_symlink():
        raise RuntimeError("Scheduler 数据库路径不能是符号链接")
    return configured.resolve()


def run_market_refresh_job() -> dict:
    """Refresh none raw market data first, then qfq model inputs in one serialized job."""
    assert_schema_migrated()
    from ashare.data.market_refresh_service import (
        create_market_refresh,
        run_market_refresh,
    )
    from ashare.source_manager import is_source_available

    today = now_shanghai_naive().date()
    task_results = []
    warnings = []
    for index, adjust_type in enumerate(("none", "qfq")):
        # The first parent refresh registers default sources before checking
        # availability; only gate the second adjustment pass on that result.
        if index > 0 and not is_source_available("baostock"):
            warning = (
                f"Baostock 当前不可用或处于冷却期；"
                f"本次 {adjust_type} 口径刷新延后到下一次计划任务"
            )
            warnings.append(warning)
            logger.warning(
                "market_refresh_adjustment_deferred",
                extra={"adjust_type": adjust_type, "reason": warning},
            )
            break

        options = {
            "scope": "all",
            "mode": "incremental",
            "active_only": True,
            "adjust_type": adjust_type,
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
        task_result = {
            "task_id": created["task_id"],
            "adjust_type": adjust_type,
            "status": result.get("status"),
            "success_count": result.get("success_count"),
            "failed_count": result.get("failed_count"),
            "warnings": result.get("warnings") or [],
        }
        task_results.append(task_result)
        logger.info("market_refresh_finished", extra=task_result)
        if result.get("status") != "completed":
            warnings.extend(result.get("warnings") or [])
            _send_alert(
                "market_refresh_incomplete",
                f"{adjust_type} 口径行情刷新未完整完成，需检查任务详情和数据质量报告",
                {
                    "task_id": created["task_id"],
                    "adjust_type": adjust_type,
                    "status": result.get("status"),
                    "warning_count": len(result.get("warnings") or []),
                },
            )

    completed = len(task_results) == 2 and all(
        item["status"] == "completed" for item in task_results
    )
    return {
        "status": "completed" if completed else "partial",
        "task_ids": [item["task_id"] for item in task_results],
        "task_results": task_results,
        "warnings": warnings,
    }




def run_daily_price_limit_refresh_job() -> dict:
    """Refresh price limits for the latest completed qfq bar date.

    The price-limit service fetches and persists the corresponding unadjusted
    Baostock market snapshot; requiring an existing unadjusted bar here would
    prevent first-time bootstrap on a fresh database.
    """
    assert_schema_migrated()
    from sqlalchemy import func, select

    from ashare.database import DailyBar, SessionLocal

    bar_source = os.getenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock").strip()
    if not bar_source:
        raise ValueError("STOCK1_PRICE_LIMIT_BAR_SOURCE 不能为空")
    today = now_shanghai_naive().date()
    with SessionLocal() as session:
        trade_date = session.scalar(select(func.max(DailyBar.trade_date)).where(
            DailyBar.source == bar_source,
            DailyBar.adjust_type == "qfq",
            DailyBar.trade_date <= today,
            DailyBar.quality_status == "passed",
        ))
    if trade_date is None:
        logger.warning(
            "daily_price_limit_refresh_skipped",
            extra={"reason": "no_verified_qfq_bars", "bar_source": bar_source},
        )
        return {"status": "skipped", "reason": "no_verified_qfq_bars"}

    limit_provider = os.getenv(
        "STOCK1_PRICE_LIMIT_PROVIDER", "baostock"
    ).strip().lower()
    if limit_provider == "baostock":
        from ashare.data.baostock_price_limit_provider import (
            fetch_and_store_baostock_daily_price_limits,
        )
        if bar_source != "baostock":
            raise ValueError(
                "免费 Baostock 涨跌停规则引擎要求 STOCK1_PRICE_LIMIT_BAR_SOURCE=baostock"
            )
        result = fetch_and_store_baostock_daily_price_limits(trade_date)
    elif limit_provider == "tushare":
        from ashare.data.tushare_price_limit_provider import (
            fetch_and_store_daily_price_limits,
        )
        result = fetch_and_store_daily_price_limits(
            trade_date, bar_source=bar_source,
        )
    else:
        raise ValueError("STOCK1_PRICE_LIMIT_PROVIDER 仅支持 baostock 或 tushare")
    skipped = result.get("skipped", {})
    unknown_status = result.get(
        "unknown_status",
        sum(skipped.get(key, 0) for key in (
            "missing_listing_date", "missing_delisting_date",
            "unknown_st_state", "unsupported_board", "invalid_previous_close",
            "ipo_special_limit_unsupported",
        )),
    )
    logger.info(
        "daily_price_limit_refresh_finished",
        extra={
            "trade_date": result["trade_date"],
            "fetched": result["fetched"],
            "saved": result["saved"],
            "unknown_status": unknown_status,
        },
    )
    if unknown_status:
        _send_alert(
            "daily_price_limit_status_incomplete",
            "部分证券缺少可核验的历史涨跌停规则或状态，相关证券不会参与模拟撮合",
            {
                "trade_date": result["trade_date"],
                "unknown_status": unknown_status,
            },
        )
    return {"status": "completed", **result, "unknown_status": unknown_status}

def run_daily_fundamental_refresh_job() -> dict:
    """Incrementally refresh published financial indicators for listed A shares."""
    assert_schema_migrated()
    from datetime import date as date_type
    from ashare.data.baostock_fundamental_provider import (
        refresh_market_baostock_financial_indicators,
    )

    today = now_shanghai_naive().date()
    result = refresh_market_baostock_financial_indicators(
        date_type(2007, 1, 1), today, incremental=True,
    )
    logger.info(
        "daily_fundamental_refresh_finished",
        extra={
            "stocks": result["stocks"],
            "fetched": result["fetched"],
            "saved": result["saved"],
            "failed_count": result["failed_count"],
        },
    )
    if result["failed_count"]:
        _send_alert(
            "daily_fundamental_refresh_partial",
            "部分股票财务指标采集失败，已记录失败证券并继续处理其他股票",
            {
                "failed_count": result["failed_count"],
                "source": result["source"],
            },
        )
    return {"status": "completed", **result}


def _load_stale_refresh_task_ids(after_task_id, stale_before, limit):
    """Load stale leases and retryable partial parents in one bounded keyset page."""
    from sqlalchemy import and_, exists, or_
    from ashare.database import CollectTask, DataSource, SessionLocal

    now = now_shanghai_naive()
    source_available = exists().where(
        DataSource.source == "baostock",
        DataSource.enabled == 1,
        or_(
            DataSource.cooldown_until.is_(None),
            DataSource.cooldown_until <= now,
        ),
    )
    stale_lease = and_(
        CollectTask.status.in_(("running", "resuming")),
        or_(
            CollectTask.heartbeat_at.is_(None),
            CollectTask.heartbeat_at <= stale_before,
        ),
    )
    retryable_partial = and_(
        CollectTask.status == "partial",
        CollectTask.failed_count > 0,
        CollectTask.finished_at <= stale_before,
        source_available,
    )

    session = SessionLocal()
    try:
        rows = (
            session.query(CollectTask.id)
            .filter(
                CollectTask.id > after_task_id,
                CollectTask.task_type == "market_refresh",
                or_(stale_lease, retryable_partial),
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

    The page size bounds database result memory, not the total recovery pass.
    Advancing the keyset cursor even when an individual resume fails prevents
    the same oldest failures from starving later stale tasks on every interval.
    """
    from ashare.data.market_refresh_service import (
        STALE_SECONDS,
        resume_market_refresh,
    )

    batch_limit = _bounded_int(
        "STOCK1_RECOVERY_BATCH_SIZE", 20, 1, 500
    )
    stale_before = now_shanghai_naive() - timedelta(seconds=STALE_SECONDS)
    after_task_id = 0
    candidate_count = 0
    batch_count = 0
    resumed = []
    incomplete = []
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
                status = result.get("status")
                resumed.append({
                    "task_id": task_id,
                    "status": status,
                })
                if status != "completed":
                    warning_count = len(result.get("warnings") or [])
                    incomplete.append({
                        "task_id": task_id,
                        "status": status,
                        "warning_count": warning_count,
                    })
                    logger.warning(
                        "market_refresh_recovery_incomplete",
                        extra={
                            "task_id": task_id,
                            "status": status,
                            "warning_count": warning_count,
                        },
                    )
                    _send_alert(
                        "market_refresh_recovery_incomplete",
                        "中断行情刷新任务已恢复执行，但最终结果仍不完整",
                        {
                            "task_id": task_id,
                            "status": status,
                            "warning_count": warning_count,
                        },
                    )
            except Exception as exc:
                # Exception messages may contain SQL, filesystem paths or provider
                # payloads. Keep operational summaries and logs type-only.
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
        "incomplete": incomplete,
        "failed": failed,
    }
    logger.info(
        "market_refresh_recovery_finished",
        extra={
            "candidate_count": candidate_count,
            "batch_count": batch_count,
            "success_count": len(resumed) - len(incomplete),
            "incomplete_count": len(incomplete),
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
                "exception_type": type(event.exception).__name__,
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


def _reject_symlinked_lock_parent(lock_path: Path) -> None:
    """Reject symlinked or non-directory ancestors before creating a lock file."""
    parent = lock_path.absolute().parent
    for ancestor in (parent, *parent.parents):
        try:
            info = os.lstat(ancestor)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise RuntimeError(
                "Scheduler lock parent directories must not be symbolic links"
            )
        if not stat.S_ISDIR(info.st_mode):
            raise RuntimeError(
                "Scheduler lock parent path components must be directories"
            )


def _open_scheduler_lock_parent(lock_path: Path):
    """Open/create every lock parent through pinned directory descriptors.

    On POSIX, dir_fd traversal prevents a parent path from being swapped for a
    symlink between a pathname check and opening the lock file.
    """
    absolute = Path(os.path.abspath(str(lock_path.expanduser())))
    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    parent_fd = os.open(os.path.sep, directory_flags)
    try:
        for component in absolute.parent.parts[1:]:
            try:
                next_fd = os.open(
                    component, directory_flags, dir_fd=parent_fd
                )
            except FileNotFoundError:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=parent_fd)
                except FileExistsError:
                    pass
                try:
                    next_fd = os.open(
                        component, directory_flags, dir_fd=parent_fd
                    )
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise RuntimeError(
                            "Scheduler lock parent directories must not be symbolic links"
                        ) from exc
                    raise
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise RuntimeError(
                        "Scheduler lock parent directories must not be symbolic links"
                    ) from exc
                raise
            try:
                opened = os.fstat(next_fd)
                entry = os.stat(
                    component, dir_fd=parent_fd, follow_symlinks=False
                )
                if (
                    not stat.S_ISDIR(opened.st_mode)
                    or not stat.S_ISDIR(entry.st_mode)
                    or opened.st_dev != entry.st_dev
                    or opened.st_ino != entry.st_ino
                ):
                    raise RuntimeError(
                        "Scheduler lock parent path changed or is not a directory"
                    )
            except Exception:
                os.close(next_fd)
                raise
            os.close(parent_fd)
            parent_fd = next_fd
        return parent_fd, absolute.name
    except Exception:
        os.close(parent_fd)
        raise


def _acquire_scheduler_lock():
    """Hold an OS-level lock in the shared data volume to prevent duplicate schedulers."""
    lock_path = Path(
        os.getenv(
            "STOCK1_SCHEDULER_LOCK_FILE",
            str(PROJECT_ROOT / "data" / ".scheduler.lock"),
        )
    ).expanduser()
    descriptor = None
    stream = None
    parent_fd = None
    if os.name == "nt":
        _reject_symlinked_lock_parent(lock_path)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        _reject_symlinked_lock_parent(lock_path)
        if lock_path.is_symlink():
            raise RuntimeError("Scheduler lock path must not be a symbolic link")
        stream = lock_path.open("a+b")
    else:
        try:
            parent_fd, lock_name = _open_scheduler_lock_parent(lock_path)
            flags = (
                os.O_RDWR | os.O_CREAT | os.O_APPEND
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            descriptor = os.open(
                lock_name, flags, 0o600, dir_fd=parent_fd
            )
            lock_info = os.fstat(descriptor)
            path_info = os.stat(
                lock_name, dir_fd=parent_fd, follow_symlinks=False
            )
            if (
                not stat.S_ISREG(lock_info.st_mode)
                or not stat.S_ISREG(path_info.st_mode)
                or path_info.st_dev != lock_info.st_dev
                or path_info.st_ino != lock_info.st_ino
            ):
                raise RuntimeError(
                    "Scheduler lock path changed during open or is not a regular file"
                )
            if lock_info.st_nlink != 1:
                raise RuntimeError(
                    "Scheduler lock path must have exactly one hard link"
                )
            os.fchmod(descriptor, 0o600)
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            stream = os.fdopen(descriptor, "a+b")
            descriptor = None
        except RuntimeError:
            if descriptor is not None:
                os.close(descriptor)
            raise
        except OSError as exc:
            if descriptor is not None:
                os.close(descriptor)
            if exc.errno == errno.ELOOP:
                raise RuntimeError(
                    "Scheduler lock path must not be a symbolic link"
                ) from exc
            raise RuntimeError(
                "Scheduler lock could not be safely opened or is already held"
            ) from exc
        finally:
            if parent_fd is not None:
                os.close(parent_fd)
    if os.name == "nt":
        try:
            import msvcrt

            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            stream.close()
            raise RuntimeError(
                "Another Stock1 scheduler already holds the lock"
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


def run_model_lifecycle_monitor_job() -> dict:
    """Monitor model shadow rollouts against their explicitly bound paper accounts."""
    assert_schema_migrated()
    from ashare.ml.model_lifecycle_monitor import monitor_model_rollouts

    result = monitor_model_rollouts()
    if result["rolled_back"]:
        _send_alert(
            "model_rollout_auto_rollback",
            "模型灰度模拟交易监控触发自动回滚",
            result,
        )
    if result.get("promoted"):
        _send_alert(
            "model_rollout_auto_promoted",
            "候选模型通过模拟账户净值灰度验证并晋级为冠军模型",
            result,
        )
    if result.get("cancellation_failures"):
        _send_alert(
            "model_rollout_order_cancellation_failed",
            "模型灰度结束后仍有模拟订单未能自动撤销",
            result,
        )
    logger.info("model_lifecycle_rollout_monitor_finished", extra=result)
    return result



def run_model_rollout_paper_execution_job() -> dict:
    """Place and match candidate orders only in bound simulation accounts."""
    assert_schema_migrated()
    from ashare.ml.model_lifecycle_execution import run_shadow_paper_execution

    result = run_shadow_paper_execution()
    logger.info("model_rollout_paper_execution_finished", extra=result)
    if result.get("skipped"):
        _send_alert(
            "model_rollout_paper_execution_skipped",
            "部分模型灰度模拟交易因行情或涨跌停数据不完整而跳过",
            result,
        )
    if result.get("failed"):
        _send_alert(
            "model_rollout_paper_execution_failed",
            "部分模型候选灰度模拟执行失败，其他账户已继续处理；请检查失败明细",
            result,
        )
    return result


def recover_model_lifecycle_at_startup() -> dict:
    """Reconcile shadow rollouts and retry stale-order cancellation before jobs start."""
    try:
        return run_model_lifecycle_monitor_job()
    except Exception as exc:
        logger.error(
            "model_lifecycle_recovery_startup_failed",
            extra={"exception_type": type(exc).__name__},
        )
        _send_alert(
            "model_lifecycle_recovery_startup_failed",
            "调度器启动时恢复模型灰度生命周期失败",
            {"exception_type": type(exc).__name__},
        )
        return {"status": "failed", "exception_type": type(exc).__name__}


def run_price_alert_evaluation_job() -> dict:
    """Evaluate all active owner-scoped smart alert rules without running any data collection."""
    assert_schema_migrated()
    from ashare.data.alert_rules_v2_service import evaluate_alert_rules

    result = evaluate_alert_rules(owner_id=None)
    logger.info("smart_alert_evaluation_finished", extra={
        "evaluated_rules": result["evaluated_rules"],
        "new_trigger_events": len(result["triggered"]),
        "unavailable_rules": len(result["unavailable_rules"]),
        "expired_rules": len(result["expired_rule_ids"]),
    })
    return {"status": "completed", **result}


def run_stock_pool_training_queue_job() -> dict:
    """Claim and process at most one durable model-training task."""
    from ashare.ml.stock_pool_training_queue import process_one_stock_pool_training_task

    result = process_one_stock_pool_training_task()
    if result.get("status") == "processed":
        logger.info("stock_pool_training_task_processed", extra=result)
    return result


def build_scheduler() -> BlockingScheduler:
    refresh_hour = _bounded_int("STOCK1_SCHEDULER_HOUR", 16, 0, 23)
    refresh_minute = _bounded_int("STOCK1_SCHEDULER_MINUTE", 30, 0, 59)
    recovery_interval = _bounded_int(
        "STOCK1_RECOVERY_INTERVAL_SECONDS", 60, 15, 3600
    )
    price_limit_hour = _bounded_int("STOCK1_PRICE_LIMIT_HOUR", 17, 0, 23)
    price_limit_minute = _bounded_int("STOCK1_PRICE_LIMIT_MINUTE", 15, 0, 59)
    fundamental_hour = _bounded_int("STOCK1_FUNDAMENTAL_REFRESH_HOUR", 19, 0, 23)
    fundamental_minute = _bounded_int("STOCK1_FUNDAMENTAL_REFRESH_MINUTE", 0, 0, 59)

    scheduler = BlockingScheduler(timezone=TZ)
    scheduler.add_listener(_job_listener, EVENT_JOB_ERROR | EVENT_JOB_MISSED)
    training_queue_interval = _bounded_int(
        "STOCK1_MODEL_TRAINING_QUEUE_INTERVAL_SECONDS", 5, 5, 60
    )
    scheduler.add_job(
        run_stock_pool_training_queue_job,
        IntervalTrigger(seconds=training_queue_interval, timezone=TZ),
        id="stock_pool_training_queue",
        name="股票池模型训练持久化队列 Worker",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=training_queue_interval,
        replace_existing=True,
    )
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
    # Price-limit collection is independently opt-in; Baostock is the free default
    # provider, while Tushare is available only when explicitly selected.
    price_limit_enabled = os.getenv(
        "STOCK1_PRICE_LIMIT_REFRESH_ENABLED", "false"
    ).strip().lower() in {"1", "true", "yes", "on"}
    if price_limit_enabled:
        scheduler.add_job(
            run_daily_price_limit_refresh_job,
            CronTrigger(
                day_of_week="mon-fri",
                hour=price_limit_hour,
                minute=price_limit_minute,
                timezone=TZ,
            ),
            id="daily_price_limit_refresh",
            name="A股历史涨跌停价格刷新",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
            replace_existing=True,
        )
    fundamental_enabled = os.getenv(
        "STOCK1_FUNDAMENTAL_REFRESH_ENABLED", "false"
    ).strip().lower() in {"1", "true", "yes", "on"}
    if fundamental_enabled:
        scheduler.add_job(
            run_daily_fundamental_refresh_job,
            CronTrigger(
                day_of_week="mon-fri",
                hour=fundamental_hour,
                minute=fundamental_minute,
                timezone=TZ,
            ),
            id="daily_fundamental_refresh",
            name="免费财务指标增量刷新",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
            replace_existing=True,
        )
    rollout_auto_execution_enabled = os.getenv(
        "STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED", "false"
    ).strip().lower() in {"1", "true", "yes", "on"}
    if rollout_auto_execution_enabled:
        if not price_limit_enabled:
            raise ValueError(
                "模型灰度自动模拟交易要求 STOCK1_PRICE_LIMIT_REFRESH_ENABLED=true"
            )
        limit_provider = os.getenv(
            "STOCK1_PRICE_LIMIT_PROVIDER", "baostock"
        ).strip().lower()
        limit_bar_source = os.getenv(
            "STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock"
        ).strip().lower()
        if not limit_provider or limit_provider != limit_bar_source:
            raise ValueError(
                "模型灰度自动模拟交易要求涨跌停数据源与行情数据源一致"
            )
        execution_hour = _bounded_int(
            "STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR", 17, 0, 23
        )
        execution_minute = _bounded_int(
            "STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE", 45, 0, 59
        )
        execution_clock = execution_hour * 60 + execution_minute
        refresh_clock = refresh_hour * 60 + refresh_minute
        price_limit_clock = price_limit_hour * 60 + price_limit_minute
        if execution_clock <= max(refresh_clock, price_limit_clock):
            raise ValueError(
                "模型灰度自动模拟交易时间必须晚于当日行情和涨跌停数据刷新时间"
            )
        fundamental_enabled = os.getenv(
            "STOCK1_FUNDAMENTAL_REFRESH_ENABLED", "false"
        ).strip().lower() in {"1", "true", "yes", "on"}
        if fundamental_enabled:
            fundamental_clock = fundamental_hour * 60 + fundamental_minute
            if execution_clock <= fundamental_clock:
                raise ValueError(
                    "模型灰度自动模拟交易时间必须晚于当日财务数据刷新时间"
                )
        scheduler.add_job(
            run_model_rollout_paper_execution_job,
            CronTrigger(
                day_of_week="mon-fri",
                hour=execution_hour,
                minute=execution_minute,
                timezone=TZ,
            ),
            id="model_rollout_paper_execution",
            name="模型候选自动模拟交易与次日订单准备",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
            replace_existing=True,
        )

    price_alert_interval = _bounded_int(
        "STOCK1_PRICE_ALERT_EVALUATION_SECONDS", 300, 60, 3600
    )
    price_alert_enabled = os.getenv(
        "STOCK1_PRICE_ALERT_EVALUATION_ENABLED", "false"
    ).strip().lower() in {"1", "true", "yes", "on"}
    if price_alert_enabled:
        scheduler.add_job(
            run_price_alert_evaluation_job,
            IntervalTrigger(seconds=price_alert_interval, timezone=TZ),
            id="price_alert_rule_evaluation",
            name="个人多类型智能预警规则自动评估",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=price_alert_interval,
            replace_existing=True,
        )

    lifecycle_monitor_interval = _bounded_int(
        "STOCK1_MODEL_LIFECYCLE_MONITOR_SECONDS", 300, 60, 3600
    )
    scheduler.add_job(
        run_model_lifecycle_monitor_job,
        IntervalTrigger(seconds=lifecycle_monitor_interval, timezone=TZ),
        id="model_lifecycle_rollout_monitor",
        name="模型灰度模拟交易监控与异常回滚",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=lifecycle_monitor_interval,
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
        # One-shot refreshes share the scheduler process lock to prevent overlap.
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
                extra={"exception_type": type(exc).__name__},
            )
            _send_alert(
                "market_refresh_recovery_startup_failed",
                "调度器启动时恢复中断任务失败",
                {"exception_type": type(exc).__name__},
            )
        try:
            recover_model_lifecycle_at_startup()
        except Exception as exc:
            # Keep startup resilient even if alert delivery itself raises.
            logger.error(
                "model_lifecycle_recovery_startup_unhandled",
                extra={"exception_type": type(exc).__name__},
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
                    # even when start() exits with an unexpected exception.
                    scheduler.shutdown(wait=True)
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm_handler)
    finally:
        _release_scheduler_lock(lock_stream)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
