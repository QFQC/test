"""Single-instance scheduler for daily market refresh and verified DB backups."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import logging
import math
import os
import shutil
import signal
import stat
import tempfile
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
    return {"status": "completed", **result}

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


def _ensure_backup_capacity(database: Path, destinations: list[tuple[str, Path]]) -> dict:
    """Fail before backup writes when target filesystems lack safe headroom."""
    database_size = database.stat().st_size
    reserve_bytes = _bounded_int(
        "STOCK1_BACKUP_MIN_FREE_BYTES", 67108864, 0, 1099511627776
    )
    # Online backup may include pages not reflected in a concurrently growing
    # main database file. Keep 25% growth headroom plus a fixed free-space reserve.
    required_bytes = database_size + max(database_size // 4, 16777216) + reserve_bytes
    checked = []
    for label, destination in destinations:
        probe = destination
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if not probe.is_dir():
            raise RuntimeError(f"Backup {label} destination has no accessible directory.")
        free_bytes = shutil.disk_usage(probe).free
        if free_bytes < required_bytes:
            raise RuntimeError(
                f"Insufficient free space for backup {label}: "
                f"requires at least {required_bytes} bytes, has {free_bytes} bytes."
            )
        checked.append({"destination": label, "free_bytes": free_bytes,
                        "required_bytes": required_bytes})
    return {"required_bytes": required_bytes, "destinations": checked}


def run_database_backup_job() -> dict:
    """Create and verify a MySQL logical backup in production."""
    assert_schema_migrated()
    from ashare.database import engine as configured_engine
    if configured_engine.dialect.name == "mysql":
        from ashare.data.mysql_backup import backup_mysql_database

        database_url = os.getenv("STOCK1_DATABASE_URL", "").strip()
        if not database_url:
            raise RuntimeError("MySQL 备份任务缺少 STOCK1_DATABASE_URL")
        backup_dir = Path(
            os.getenv("STOCK1_BACKUP_DIR", "/app/data/backups")
        ).expanduser()
        export_dir_value = os.getenv("STOCK1_BACKUP_EXPORT_DIR", "").strip()
        export_dir = Path(export_dir_value).expanduser() if export_dir_value else None
        retention_days = _bounded_int(
            "STOCK1_BACKUP_RETENTION_DAYS", 30, 1, 3650
        )
        min_free_bytes = _bounded_int(
            "STOCK1_BACKUP_MIN_FREE_BYTES", 64 * 1024 * 1024,
            1024 * 1024, 1024 * 1024 * 1024,
        )
        result = backup_mysql_database(
            database_url,
            backup_dir,
            export_dir=export_dir,
            retention_days=retention_days,
            min_free_bytes=min_free_bytes,
        )
        logger.info(
            "mysql_database_backup_finished",
            extra={
                "backup_filename": Path(result["backup_path"]).name,
                "size_bytes": result["size_bytes"],
                "exported": bool(result["exported_backup_path"]),
                "local_removed": result["local_removed"],
                "exported_removed": result["exported_removed"],
            },
        )
        return result

    from database_admin import (
        _fsync_directory,
        _restrict_file_permissions,
        backup_database,
        verify_database,
    )

    database = _database_path()
    backup_dir_input = Path(
        os.getenv("STOCK1_BACKUP_DIR", str(database.parent / "backups"))
    ).expanduser()
    if backup_dir_input.is_symlink():
        raise RuntimeError("本地备份目录不能是符号链接")
    backup_dir = backup_dir_input.resolve()
    retention_days = _bounded_int(
        "STOCK1_BACKUP_RETENTION_DAYS", 30, 1, 3650
    )
    export_dir_value = os.getenv("STOCK1_BACKUP_EXPORT_DIR", "").strip()
    export_dir_input = Path(export_dir_value).expanduser() if export_dir_value else None
    if export_dir_input is not None and export_dir_input.is_symlink():
        raise RuntimeError("外部备份导出目录不能是符号链接")
    export_dir = export_dir_input.resolve() if export_dir_input is not None else None
    if export_dir is not None and export_dir == backup_dir:
        raise ValueError(
            "backup export destination must differ from local backup directory"
        )
    capacity_targets = [("local", backup_dir)]
    if export_dir is not None:
        capacity_targets.append(("export", export_dir))
    capacity = _ensure_backup_capacity(database, capacity_targets)

    backup = backup_database(database, backup_dir)
    verification = verify_database(backup)
    exported_backup = None
    exported_sha256 = None
    if export_dir is not None:
        export_dir.mkdir(parents=True, exist_ok=True)
        exported_backup = export_dir / backup.name
        if exported_backup.resolve() == backup.resolve():
            raise ValueError("backup export destination must differ from local backup")
        manifest = exported_backup.with_name(exported_backup.name + ".sha256")
        if os.path.lexists(exported_backup) or os.path.lexists(manifest):
            raise FileExistsError(
                f"backup export recovery point already exists: {exported_backup.name}"
            )
        # Stage inside the destination filesystem. Hard-link publication is
        # atomic and never overwrites an existing export or manifest.
        with tempfile.TemporaryDirectory(
            prefix=".stock1-backup-export-", dir=str(export_dir)
        ) as staging_directory:
            temporary_export = Path(staging_directory) / exported_backup.name
            temporary_manifest = Path(staging_directory) / (exported_backup.name + ".sha256")
            shutil.copy2(backup, temporary_export)
            _restrict_file_permissions(temporary_export)
            with temporary_export.open("rb+") as stream:
                os.fsync(stream.fileno())
            verify_database(temporary_export)
            with backup.open("rb") as stream:
                source_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
            with temporary_export.open("rb") as stream:
                exported_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
            if source_sha256 != exported_sha256:
                raise RuntimeError(
                    "Backup export checksum does not match the verified local backup."
                )
            with temporary_manifest.open(
                "w", encoding="ascii", newline="\n"
            ) as stream:
                stream.write(f"{exported_sha256}  {exported_backup.name}\n")
                stream.flush()
                os.fsync(stream.fileno())
            _restrict_file_permissions(temporary_manifest)

            # Publish the database first and its manifest last. If interrupted
            # between links, freshness checks report an incomplete export.
            os.link(temporary_export, exported_backup)
            # Keep published artifacts single-link for concurrent validators.
            temporary_export.unlink()
            os.link(temporary_manifest, manifest)
            temporary_manifest.unlink()
            _fsync_directory(export_dir)


    cutoff = time.time() - retention_days * 86400

    def prune_verified_recovery_points(directory):
        # Never age-delete crash orphans, legacy artifacts, malformed manifests,
        # symlinks, special files or hard-linked files. Verify checksum and
        # SQLite integrity against the same pinned staged snapshot.
        from database_admin import verify_backup_snapshot

        pruned = 0
        for candidate in directory.glob(f"{database.stem}_backup_*.db"):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            try:
                if candidate.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            check = verify_backup_snapshot(candidate)
            if not check["manifest_valid"]:
                logger.warning(
                    "backup_retention_preserved_unverified_artifact",
                    extra={"backup_filename": candidate.name,
                           "reason": check["reason"]},
                )
                continue
            if check.get("sqlite_integrity") != "ok" or check.get(
                "foreign_key_violations", 0
            ):
                logger.warning(
                    "backup_retention_preserved_sqlite_integrity_failure",
                    extra={"backup_filename": candidate.name,
                           "exception_type": check.get("sqlite_exception_type", "IntegrityCheckFailed")},
                )
                continue
            manifest = candidate.with_name(candidate.name + ".sha256")
            candidate.unlink()
            manifest.unlink()
            pruned += 1
        return pruned

    removed = prune_verified_recovery_points(backup_dir)
    exported_removed = (
        prune_verified_recovery_points(export_dir)
        if export_dir_value else 0
    )

    result = {
        "database": str(database),
        "backup": str(backup),
        "verification": verification,
        "exported_backup": str(exported_backup) if exported_backup else None,
        "exported_sha256": exported_sha256,
        "retention_days": retention_days,
        "capacity_preflight": capacity,
        "expired_backups_removed": removed,
        "expired_exports_removed": exported_removed,
    }
    logger.info(
        "database_backup_finished",
        extra={
            "backup_filename": backup.name,
            "exported_backup_filename": exported_backup.name if exported_backup else None,
            "sha256": exported_sha256,
            "expired_backups_removed": removed,
            "expired_exports_removed": exported_removed,
        },
    )
    return result



def check_backup_freshness() -> dict:
    """Alert when the configured external backup export is missing or stale."""
    export_dir_value = os.getenv("STOCK1_BACKUP_EXPORT_DIR", "").strip()
    if not export_dir_value:
        return {"status": "disabled"}

    max_age_hours = _bounded_int(
        "STOCK1_BACKUP_MAX_AGE_HOURS", 36, 1, 168
    )
    export_dir_input = Path(export_dir_value).expanduser()
    if export_dir_input.is_symlink():
        details = {"max_age_hours": max_age_hours, "reason": "symlink_directory"}
        _send_alert(
            "backup_export_directory_unsafe",
            "外部备份目录不能是符号链接",
            details,
        )
        return {"status": "unsafe", "age_seconds": None, **details}
    export_dir = export_dir_input.resolve()
    if not export_dir.is_dir():
        _send_alert(
            "backup_export_missing",
            "外部备份目录不存在或不可访问",
            {"max_age_hours": max_age_hours},
        )
        return {"status": "missing", "age_seconds": None}

    database_stem = _database_path().stem
    candidates = []
    for candidate in export_dir.glob(f"{database_stem}_backup_*.db"):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            modified_at = candidate.stat().st_mtime
        except OSError:
            continue
        candidates.append((modified_at, candidate))

    if not candidates:
        _send_alert(
            "backup_export_missing",
            "未找到可用的外部SQLite备份文件",
            {"max_age_hours": max_age_hours},
        )
        return {"status": "missing", "age_seconds": None}

    modified_at, latest = max(candidates, key=lambda item: item[0])
    age_seconds = max(0, int(time.time() - modified_at))
    manifest = latest.with_name(latest.name + ".sha256")
    manifest_present = manifest.is_file() and not manifest.is_symlink()
    details = {
        "filename": latest.name,
        "age_seconds": age_seconds,
        "max_age_hours": max_age_hours,
        "manifest_present": manifest_present,
    }

    if not manifest_present:
        _send_alert(
            "backup_manifest_missing",
            "最新外部备份缺少SHA256清单",
            details,
        )
        return {"status": "incomplete", **details}

    # Preserve manifest validation as a separate gate even for stale backups;
    # only the more expensive SQLite check is skipped once the age is stale.
    from database_admin import verify_backup_manifest

    try:
        manifest_check = verify_backup_manifest(latest)
    except Exception as exc:
        details["manifest_valid"] = False
        _send_alert(
            "backup_export_integrity_failed",
            "外部SQLite备份SHA256清单校验失败",
            {**details, "exception_type": type(exc).__name__},
        )
        return {"status": "corrupt", **details}
    if manifest_check is None:
        details["manifest_valid"] = False
        _send_alert(
            "backup_manifest_missing",
            "最新外部备份缺少SHA256清单",
            details,
        )
        return {"status": "incomplete", **details}
    details["manifest_valid"] = True

    if age_seconds > max_age_hours * 3600:
        _send_alert(
            "backup_export_stale",
            "外部SQLite备份已超过允许的新鲜度阈值",
            details,
        )
        return {"status": "stale", **details}

    from database_admin import verify_backup_snapshot

    snapshot_check = verify_backup_snapshot(latest)
    details["manifest_valid"] = snapshot_check["manifest_valid"]
    if not snapshot_check["manifest_valid"]:
        _send_alert(
            "backup_export_integrity_failed",
            "外部SQLite备份SHA256清单校验失败",
            {**details, "reason": snapshot_check["reason"]},
        )
        return {"status": "corrupt", **details}

    if snapshot_check.get("reason") == "snapshot_verification_failed" and snapshot_check.get("sqlite_integrity") is None:
        details["verification_exception_type"] = snapshot_check.get(
            "sqlite_exception_type", "VerificationUnavailable"
        )
        _send_alert(
            "backup_export_verification_unavailable",
            "外部SQLite备份清单有效，但暂时无法完成数据库完整性验证",
            details,
        )
        return {"status": "unverified", **details}

    details["sqlite_integrity"] = snapshot_check.get("sqlite_integrity")
    details["foreign_key_violations"] = snapshot_check.get(
        "foreign_key_violations", 0
    )
    if details["sqlite_integrity"] != "ok" or details["foreign_key_violations"]:
        details["sqlite_integrity"] = "failed"
        details["sqlite_exception_type"] = snapshot_check.get(
            "sqlite_exception_type", "IntegrityCheckFailed"
        )
        _send_alert(
            "backup_export_sqlite_integrity_failed",
            "外部SQLite备份未通过数据库完整性或外键检查",
            details,
        )
        return {"status": "corrupt", **details}

    logger.info(
        "backup_export_fresh",
        extra={
            "backup_filename": latest.name,
            "age_seconds": age_seconds,
            "max_age_hours": max_age_hours,
        },
    )
    return {"status": "fresh", **details}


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


def build_scheduler() -> BlockingScheduler:
    refresh_hour = _bounded_int("STOCK1_SCHEDULER_HOUR", 16, 0, 23)
    refresh_minute = _bounded_int("STOCK1_SCHEDULER_MINUTE", 30, 0, 59)
    backup_hour = _bounded_int("STOCK1_BACKUP_HOUR", 2, 0, 23)
    backup_minute = _bounded_int("STOCK1_BACKUP_MINUTE", 30, 0, 59)
    recovery_interval = _bounded_int(
        "STOCK1_RECOVERY_INTERVAL_SECONDS", 60, 15, 3600
    )
    price_limit_hour = _bounded_int("STOCK1_PRICE_LIMIT_HOUR", 17, 0, 23)
    price_limit_minute = _bounded_int("STOCK1_PRICE_LIMIT_MINUTE", 15, 0, 59)
    fundamental_hour = _bounded_int("STOCK1_FUNDAMENTAL_REFRESH_HOUR", 19, 0, 23)
    fundamental_minute = _bounded_int("STOCK1_FUNDAMENTAL_REFRESH_MINUTE", 0, 0, 59)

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
    scheduler.add_job(
        check_backup_freshness,
        CronTrigger(hour=9, minute=0, timezone=TZ),
        id="check_backup_freshness",
        name="检查外部备份新鲜度",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
        replace_existing=True,
    )
    scheduler.add_job(
        run_database_backup_job,
        CronTrigger(
            hour=backup_hour,
            minute=backup_minute,
            timezone=TZ,
        ),
        id="daily_database_backup",
        name="SQLite 在线备份与校验",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
        replace_existing=True,
    )
    return scheduler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Stock1 定时任务调度器")
    parser.add_argument(
        "--once",
        choices=("market-refresh", "backup"),
        help="立即执行一次指定任务后退出",
    )
    args = parser.parse_args(argv)

    if args.once in {"market-refresh", "backup"}:
        # One-shot maintenance commands must share the same process lock as the
        # long-running scheduler; otherwise an operator can accidentally launch
        # a second refresh/backup while the scheduled instance is active.
        lock_stream = _acquire_scheduler_lock()
        try:
            try:
                if args.once == "market-refresh":
                    run_market_refresh_job()
                else:
                    run_database_backup_job()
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
