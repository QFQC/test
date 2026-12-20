from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

import database_admin
import ashare.scheduler as scheduler


def _write_backup_manifest(backup):
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    manifest = backup.with_name(backup.name + ".sha256")
    manifest.write_text(f"{digest}  {backup.name}\n", encoding="ascii")
    return manifest



def _prepare_backup_environment(monkeypatch, tmp_path):
    database = tmp_path / "ashare.db"
    database.write_bytes(b"database")
    backup_dir = tmp_path / "backups"
    export_dir = tmp_path / "external"
    backup_dir.mkdir()
    export_dir.mkdir()

    monkeypatch.setattr(scheduler, "_database_path", lambda: database)
    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setenv("STOCK1_BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("STOCK1_BACKUP_EXPORT_DIR", str(export_dir))
    monkeypatch.setenv("STOCK1_BACKUP_RETENTION_DAYS", "30")
    monkeypatch.setenv("STOCK1_BACKUP_MAX_AGE_HOURS", "36")
    return database, backup_dir, export_dir


def test_backup_job_fails_before_writing_when_capacity_is_insufficient(
    monkeypatch, tmp_path
):
    database, _, _ = _prepare_backup_environment(monkeypatch, tmp_path)
    backup_calls = []
    monkeypatch.setattr(
        database_admin, "backup_database",
        lambda *args: backup_calls.append(args),
    )
    monkeypatch.setattr(
        scheduler.shutil, "disk_usage",
        lambda path: type("Usage", (), {"free": 1})(),
    )

    with pytest.raises(RuntimeError, match="Insufficient free space for backup local"):
        scheduler.run_database_backup_job()

    assert backup_calls == []


def test_backup_job_fails_before_writing_when_export_capacity_is_insufficient(
    monkeypatch, tmp_path
):
    database, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    backup_calls = []
    disk_checks = []

    def disk_usage(path):
        disk_checks.append(Path(path))
        # Local storage has enough capacity; only the export filesystem is full.
        return type("Usage", (), {
            "free": 10**12 if Path(path) == backup_dir else 1
        })()

    monkeypatch.setattr(
        database_admin, "backup_database",
        lambda *args: backup_calls.append(args),
    )
    monkeypatch.setattr(scheduler.shutil, "disk_usage", disk_usage)

    with pytest.raises(RuntimeError, match="Insufficient free space for backup export"):
        scheduler.run_database_backup_job()

    assert disk_checks == [backup_dir, export_dir]
    assert backup_calls == []
    assert database.exists()


def test_backup_job_rejects_export_directory_equal_to_local_before_writing(
    monkeypatch, tmp_path
):
    _, backup_dir, _ = _prepare_backup_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("STOCK1_BACKUP_EXPORT_DIR", str(backup_dir))
    backup_calls = []
    monkeypatch.setattr(
        database_admin, "backup_database",
        lambda *args: backup_calls.append(args),
    )

    with pytest.raises(ValueError, match="must differ from local backup directory"):
        scheduler.run_database_backup_job()

    assert backup_calls == []


def test_backup_job_writes_valid_sha256_manifest(monkeypatch, tmp_path):
    database, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    backup = backup_dir / "ashare_backup_20261217_020000_000001.db"
    backup.write_bytes(b"verified sqlite backup")
    verification_calls = []

    monkeypatch.setattr(
        database_admin,
        "backup_database",
        lambda source, target: backup,
    )

    def verify(path):
        verification_calls.append(Path(path))
        return {"integrity_check": "ok", "foreign_key_errors": 0}

    monkeypatch.setattr(database_admin, "verify_database", verify)

    result = scheduler.run_database_backup_job()

    exported = export_dir / backup.name
    manifest = export_dir / (backup.name + ".sha256")
    expected_hash = hashlib.sha256(backup.read_bytes()).hexdigest()

    assert result["backup"] == str(backup)
    assert result["exported_backup"] == str(exported)
    assert result["exported_sha256"] == expected_hash
    assert exported.read_bytes() == backup.read_bytes()
    assert manifest.read_text(encoding="ascii") == (
        f"{expected_hash}  {backup.name}\n"
    )
    assert exported.stat().st_nlink == 1
    assert manifest.stat().st_nlink == 1
    assert verification_calls[0] == backup
    assert verification_calls[1].name == backup.name
    assert verification_calls[1].parent.name.startswith(".stock1-backup-export-")
    assert not verification_calls[1].parent.exists()
    assert database.exists()


def test_backup_export_refuses_to_overwrite_existing_recovery_point(
    monkeypatch, tmp_path
):
    _, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    backup = backup_dir / "ashare_backup_20261217_020000_000005.db"
    backup.write_bytes(b"new verified backup")
    exported = export_dir / backup.name
    exported.write_bytes(b"existing recovery point")
    manifest = exported.with_name(exported.name + ".sha256")
    manifest.write_bytes(b"existing manifest")

    monkeypatch.setattr(
        database_admin,
        "backup_database",
        lambda source, target: backup,
    )
    monkeypatch.setattr(
        database_admin,
        "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )

    with pytest.raises(FileExistsError):
        scheduler.run_database_backup_job()

    assert exported.read_bytes() == b"existing recovery point"
    assert manifest.read_bytes() == b"existing manifest"
    assert not list(export_dir.glob(".stock1-backup-export-*"))


def test_backup_export_failure_removes_partial_export_and_manifest(
    monkeypatch, tmp_path
):
    _, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    backup = backup_dir / "ashare_backup_20261217_020000_000002.db"
    backup.write_bytes(b"verified sqlite backup")
    calls = 0

    monkeypatch.setattr(
        database_admin,
        "backup_database",
        lambda source, target: backup,
    )

    def verify(path):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("export verification failed")
        return {"integrity_check": "ok", "foreign_key_errors": 0}

    monkeypatch.setattr(database_admin, "verify_database", verify)

    with pytest.raises(RuntimeError, match="export verification failed"):
        scheduler.run_database_backup_job()

    assert not (export_dir / backup.name).exists()
    assert not (export_dir / (backup.name + ".tmp")).exists()
    assert not (export_dir / (backup.name + ".sha256.tmp")).exists()
    assert not (export_dir / (backup.name + ".sha256")).exists()


def test_backup_job_prunes_expired_local_and_exported_backups(
    monkeypatch, tmp_path
):
    _, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    monkeypatch.setenv("STOCK1_BACKUP_RETENTION_DAYS", "1")

    backup = backup_dir / "ashare_backup_20261217_020000_000003.db"
    backup.write_bytes(b"new backup")
    expired_local = backup_dir / "ashare_backup_20200101_000000_000000.db"
    expired_local.write_bytes(b"expired local")
    expired_local_manifest = expired_local.with_name(
        expired_local.name + ".sha256"
    )
    _write_backup_manifest(expired_local)
    expired_export = export_dir / expired_local.name
    expired_export.write_bytes(b"expired export")
    expired_manifest = export_dir / (expired_local.name + ".sha256")
    _write_backup_manifest(expired_export)

    old_timestamp = 1_600_000_000
    os.utime(expired_local, (old_timestamp, old_timestamp))
    os.utime(expired_export, (old_timestamp, old_timestamp))

    monkeypatch.setattr(
        database_admin,
        "backup_database",
        lambda source, target: backup,
    )
    monkeypatch.setattr(
        database_admin,
        "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )

    result = scheduler.run_database_backup_job()

    assert result["expired_backups_removed"] == 1
    assert result["expired_exports_removed"] == 1
    assert not expired_local.exists()
    assert not expired_local_manifest.exists()
    assert not expired_export.exists()
    assert not expired_manifest.exists()
    assert backup.exists()
    assert (export_dir / backup.name).exists()



def test_backup_export_copy_failure_leaves_no_partial_final_file(
    monkeypatch, tmp_path
):
    _, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    backup = backup_dir / "ashare_backup_20261217_020000_000004.db"
    backup.write_bytes(b"verified sqlite backup")

    monkeypatch.setattr(
        database_admin,
        "backup_database",
        lambda source, target: backup,
    )
    monkeypatch.setattr(
        database_admin,
        "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )

    def partial_copy(source, destination):
        Path(destination).write_bytes(b"partial")
        raise OSError("simulated interrupted copy")

    monkeypatch.setattr(scheduler.shutil, "copy2", partial_copy)

    with pytest.raises(OSError, match="interrupted copy"):
        scheduler.run_database_backup_job()

    assert not (export_dir / backup.name).exists()
    assert not (export_dir / (backup.name + ".tmp")).exists()
    assert not (export_dir / (backup.name + ".sha256")).exists()



def test_scheduled_jobs_are_single_instance_and_coalesce(monkeypatch):
    built = scheduler.build_scheduler()
    expected = {
        "daily_market_refresh",
        "recover_stale_market_refreshes",
        "check_backup_freshness",
        "daily_database_backup",
    }
    jobs = {job.id: job for job in built.get_jobs()}
    assert set(jobs) == expected
    for job in jobs.values():
        assert job.max_instances == 1
        assert job.coalesce is True
        assert job.misfire_grace_time is not None and job.misfire_grace_time > 0


def test_price_limit_refresh_is_separately_opt_in(monkeypatch):
    monkeypatch.delenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", raising=False)
    assert "daily_price_limit_refresh" not in {
        job.id for job in scheduler.build_scheduler().get_jobs()
    }

    monkeypatch.setenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", "true")
    enabled = scheduler.build_scheduler()
    job = enabled.get_job("daily_price_limit_refresh")
    assert job is not None
    assert job.max_instances == 1
    assert job.coalesce is True


def test_fundamental_refresh_is_separately_opt_in(monkeypatch):
    monkeypatch.delenv("STOCK1_FUNDAMENTAL_REFRESH_ENABLED", raising=False)
    assert "daily_fundamental_refresh" not in {
        job.id for job in scheduler.build_scheduler().get_jobs()
    }

    monkeypatch.setenv("STOCK1_FUNDAMENTAL_REFRESH_ENABLED", "true")
    enabled = scheduler.build_scheduler()
    job = enabled.get_job("daily_fundamental_refresh")
    assert job is not None
    assert job.max_instances == 1
    assert job.coalesce is True


def test_daily_fundamental_refresh_uses_incremental_free_provider(monkeypatch):
    from datetime import date, datetime

    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr(
        scheduler, "now_shanghai_naive",
        lambda: datetime(2026, 12, 20, 19, 0),
    )
    captured = {}
    def fake_refresh(start_date, end_date, *, incremental):
        captured.update(start_date=start_date, end_date=end_date, incremental=incremental)
        return {
            "source": "baostock_financial", "stocks": 5200,
            "fetched": 300, "saved": 300, "failed_count": 0, "failed": [],
        }
    monkeypatch.setattr(
        "ashare.data.baostock_fundamental_provider.refresh_market_baostock_financial_indicators",
        fake_refresh,
    )

    result = scheduler.run_daily_fundamental_refresh_job()
    assert captured == {
        "start_date": date(2007, 1, 1),
        "end_date": date(2026, 12, 20),
        "incremental": True,
    }
    assert result["status"] == "completed"
    assert result["source"] == "baostock_financial"


def test_scheduler_registers_periodic_stale_task_recovery(monkeypatch):
    monkeypatch.setenv("STOCK1_RECOVERY_INTERVAL_SECONDS", "45")
    built = scheduler.build_scheduler()
    job = built.get_job("recover_stale_market_refreshes")
    assert job is not None
    assert job.trigger.interval.total_seconds() == 45
    assert job.max_instances == 1
    assert job.coalesce is True
    assert job.misfire_grace_time == 45



@pytest.mark.parametrize("value", ["0", "14", "3601", "invalid"])
def test_scheduler_recovery_interval_rejects_out_of_bounds_values(
    monkeypatch, value
):
    monkeypatch.setenv("STOCK1_RECOVERY_INTERVAL_SECONDS", value)
    with pytest.raises(ValueError, match="STOCK1_RECOVERY_INTERVAL_SECONDS"):
        scheduler.build_scheduler()



@pytest.mark.parametrize(
    ("mode", "job_name"),
    [
        ("market-refresh", "run_market_refresh_job"),
        ("backup", "run_database_backup_job"),
    ],
)
def test_one_shot_scheduler_jobs_hold_process_lock(
    monkeypatch, mode, job_name
):
    lock = object()
    events = []
    monkeypatch.setattr(
        scheduler, "_acquire_scheduler_lock",
        lambda: events.append("lock") or lock,
    )
    monkeypatch.setattr(
        scheduler, "_release_scheduler_lock",
        lambda stream: events.append(("unlock", stream)),
    )
    monkeypatch.setattr(
        scheduler, job_name,
        lambda: events.append("job"),
    )

    assert scheduler.main(["--once", mode]) == 0
    assert events == ["lock", "job", ("unlock", lock)]


def test_one_shot_scheduler_releases_lock_when_job_fails(monkeypatch):
    lock = object()
    released = []
    monkeypatch.setattr(scheduler, "_acquire_scheduler_lock", lambda: lock)
    monkeypatch.setattr(
        scheduler, "_release_scheduler_lock",
        lambda stream: released.append(stream),
    )

    def fail():
        raise RuntimeError("backup failed")

    monkeypatch.setattr(scheduler, "run_database_backup_job", fail)

    with pytest.raises(RuntimeError, match="backup failed"):
        scheduler.main(["--once", "backup"])

    assert released == [lock]



def test_scheduler_releases_lock_when_scheduler_build_fails(monkeypatch):
    lock = object()
    released = []
    monkeypatch.setenv("STOCK1_SCHEDULER_ENABLED", "true")
    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr(scheduler, "_acquire_scheduler_lock", lambda: lock)
    monkeypatch.setattr(
        scheduler, "_release_scheduler_lock",
        lambda stream: released.append(stream),
    )
    monkeypatch.setattr(scheduler, "recover_stale_market_refreshes", lambda: {})
    monkeypatch.setattr(
        scheduler, "build_scheduler",
        lambda: (_ for _ in ()).throw(ValueError("invalid schedule config")),
    )

    with pytest.raises(ValueError, match="invalid schedule config"):
        scheduler.main([])

    assert released == [lock]



def test_scheduler_handles_sigterm_with_graceful_shutdown(monkeypatch):
    lock = object()
    released = []
    installed_handlers = []
    shutdown_calls = []

    class FakeScheduler:
        running = True

        def get_jobs(self):
            return []

        def start(self):
            handler = installed_handlers[-1][1]
            handler(scheduler.signal.SIGTERM, None)

        def shutdown(self, wait=True):
            shutdown_calls.append(wait)
            self.running = False

    fake = FakeScheduler()
    monkeypatch.setenv("STOCK1_SCHEDULER_ENABLED", "true")
    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr(scheduler, "_acquire_scheduler_lock", lambda: lock)
    monkeypatch.setattr(
        scheduler, "_release_scheduler_lock",
        lambda stream: released.append(stream),
    )
    monkeypatch.setattr(scheduler, "recover_stale_market_refreshes", lambda: {})
    monkeypatch.setattr(scheduler, "build_scheduler", lambda: fake)
    monkeypatch.setattr(
        scheduler.signal, "getsignal", lambda signum: "previous-handler"
    )
    monkeypatch.setattr(
        scheduler.signal, "signal",
        lambda signum, handler: installed_handlers.append((signum, handler)),
    )

    assert scheduler.main([]) == 0
    assert shutdown_calls == [True]
    assert released == [lock]
    assert installed_handlers[-1] == (
        scheduler.signal.SIGTERM, "previous-handler"
    )



def test_scheduler_lock_file_is_owner_only_on_posix(monkeypatch, tmp_path):
    import stat

    if os.name == "nt":
        pytest.skip("POSIX permission bits are not enforced on Windows")

    lock_path = tmp_path / "private" / "scheduler.lock"
    monkeypatch.setenv("STOCK1_SCHEDULER_LOCK_FILE", str(lock_path))

    stream = scheduler._acquire_scheduler_lock()
    try:
        assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600
    finally:
        scheduler._release_scheduler_lock(stream)



def test_exported_backup_and_manifest_permissions_are_owner_only_on_posix(
    monkeypatch, tmp_path
):
    import stat

    if os.name == "nt":
        pytest.skip("POSIX permission bits are not enforced on Windows")

    _, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    backup = backup_dir / "ashare_backup_20261217_020000_000005.db"
    backup.write_bytes(b"verified sqlite backup")
    monkeypatch.setattr(
        database_admin, "backup_database", lambda source, target: backup
    )
    monkeypatch.setattr(
        database_admin,
        "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )

    scheduler.run_database_backup_job()

    exported = export_dir / backup.name
    manifest = exported.with_name(exported.name + ".sha256")
    assert stat.S_IMODE(exported.stat().st_mode) == 0o600
    assert stat.S_IMODE(manifest.stat().st_mode) == 0o600



def test_send_alert_posts_json_to_https_webhook(monkeypatch):
    import json

    captured = {}

    class FakeResponse:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, request, timeout):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse()

    monkeypatch.setenv(
        "STOCK1_ALERT_WEBHOOK_URL",
        "https://alerts.example.invalid/hook/secret-token",
    )
    monkeypatch.setenv("STOCK1_ALERT_TIMEOUT_SECONDS", "3")
    monkeypatch.setattr(scheduler, "build_opener", lambda *handlers: FakeOpener())

    assert scheduler._send_alert(
        "scheduled_job_failed", "定时任务执行失败", {"job_id": "daily_database_backup"}
    )
    assert captured["url"].endswith("/secret-token")
    assert captured["method"] == "POST"
    assert captured["timeout"] == 3.0
    assert captured["payload"]["event"] == "scheduled_job_failed"
    assert captured["payload"]["details"] == {
        "job_id": "daily_database_backup"
    }


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://alerts.example.invalid/hook",
        "https://user:password@alerts.example.invalid/hook",
        "https://alerts.example.invalid/hook#fragment",
        "not-a-url",
    ],
)
def test_send_alert_rejects_unsafe_webhook_urls(monkeypatch, endpoint):
    monkeypatch.setenv("STOCK1_ALERT_WEBHOOK_URL", endpoint)
    assert not scheduler._send_alert("test", "test")


def test_send_alert_in_flight_duplicate_is_not_reported_as_delivered(monkeypatch):
    monkeypatch.setenv(
        "STOCK1_ALERT_WEBHOOK_URL", "https://alerts.example.invalid/hook"
    )
    key_material = scheduler.json.dumps(
        {"event": "in_flight", "details": {"task_id": 7}},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    ).encode("utf-8")
    import hashlib

    alert_key = hashlib.sha256(key_material).hexdigest()
    scheduler._ALERT_IN_FLIGHT.add(alert_key)
    try:
        assert not scheduler._send_alert(
            "in_flight", "delivery pending", {"task_id": 7}
        )
    finally:
        scheduler._ALERT_IN_FLIGHT.discard(alert_key)


def test_send_alert_is_disabled_without_webhook(monkeypatch):
    monkeypatch.delenv("STOCK1_ALERT_WEBHOOK_URL", raising=False)
    assert not scheduler._send_alert("test", "test")


def test_send_alert_rejects_unbounded_timeout(monkeypatch):
    monkeypatch.setenv(
        "STOCK1_ALERT_WEBHOOK_URL", "https://alerts.example.invalid/hook"
    )
    monkeypatch.setenv("STOCK1_ALERT_TIMEOUT_SECONDS", "999")
    assert not scheduler._send_alert("test", "test")



def test_scheduler_job_listener_sends_failure_alert(monkeypatch):
    from types import SimpleNamespace

    sent = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: sent.append((event, details)) or True,
    )

    scheduler._job_listener(SimpleNamespace(
        exception=RuntimeError("failed"), job_id="daily_database_backup"
    ))

    assert sent == [(
        "scheduled_job_failed",
        {"job_id": "daily_database_backup", "exception_type": "RuntimeError"},
    )]


def test_scheduler_job_listener_alerts_missed_runs(monkeypatch):
    from types import SimpleNamespace

    sent = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: sent.append((event, details)) or True,
    )

    scheduler._job_listener(SimpleNamespace(
        exception=None, job_id="daily_market_refresh"
    ))

    assert sent == [(
        "scheduled_job_missed",
        {"job_id": "daily_market_refresh"},
    )]



def test_market_refresh_job_alerts_when_refresh_is_partial(monkeypatch):
    from ashare.data import market_refresh_service

    alerts = []
    captured_options = {}
    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)

    def create_parent(options):
        captured_options.update(options)
        return {
            "task_id": "parent-123",
            "worker_id": "worker-1",
            "lease_version": 2,
        }

    monkeypatch.setattr(
        market_refresh_service, "create_market_refresh", create_parent
    )
    monkeypatch.setattr(
        market_refresh_service,
        "run_market_refresh",
        lambda *args: {
            "status": "partial",
            "warnings": ["日线数据质量检查发现异常"],
            "stage_results": {},
        },
    )
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.run_market_refresh_job()

    assert result["status"] == "partial"
    assert captured_options["include_current_trade_day"] is True
    assert captured_options["calendar_end_date"] == scheduler.now_shanghai_naive().date().isoformat()
    assert alerts == [(
        "market_refresh_incomplete",
        {
            "task_id": "parent-123",
            "status": "partial",
            "warning_count": 1,
        },
    )]


def test_backup_freshness_reports_fresh_export(monkeypatch, tmp_path):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    backup = export_dir / "ashare_backup_20261218_020000_000001.db"
    import sqlite3
    connection = sqlite3.connect(backup)
    try:
        connection.execute("CREATE TABLE freshness_probe (value INTEGER)")
        connection.commit()
    finally:
        connection.close()
    import hashlib
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    backup.with_name(backup.name + ".sha256").write_text(
        f"{digest}  {backup.name}\n", encoding="ascii"
    )
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    monkeypatch.setattr(scheduler.time, "time", lambda: backup.stat().st_mtime + 60)

    result = scheduler.check_backup_freshness()

    assert result["status"] == "fresh"
    assert result["age_seconds"] == 60
    assert result["manifest_present"] is True


def test_backup_freshness_rejects_symlink_export_directory(monkeypatch, tmp_path):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    real_dir = tmp_path / "real-export"
    real_dir.mkdir()
    backup = real_dir / "ashare_backup_20261218_020000_000099.db"
    backup.write_bytes(b"backup")
    link_dir = tmp_path / "linked-export"
    try:
        link_dir.symlink_to(real_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable")
    monkeypatch.setenv("STOCK1_BACKUP_EXPORT_DIR", str(link_dir))
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.check_backup_freshness()

    assert result["status"] == "unsafe"
    assert result["reason"] == "symlink_directory"
    assert alerts == [(
        "backup_export_directory_unsafe",
        {"max_age_hours": 36, "reason": "symlink_directory"},
    )]
    assert backup.exists()


def test_backup_freshness_alerts_when_export_is_missing(monkeypatch, tmp_path):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    alerts = []
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.check_backup_freshness()

    assert result["status"] == "missing"
    assert alerts == [(
        "backup_export_missing",
        {"max_age_hours": 36},
    )]


def test_backup_freshness_alerts_when_export_is_stale(monkeypatch, tmp_path):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    backup = export_dir / "ashare_backup_20261216_020000_000001.db"
    backup.write_bytes(b"old backup")
    import hashlib
    digest = hashlib.sha256(b"old backup").hexdigest()
    backup.with_name(backup.name + ".sha256").write_text(
        f"{digest}  {backup.name}\n", encoding="ascii"
    )
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    monkeypatch.setattr(scheduler.time, "time", lambda: backup.stat().st_mtime + 37 * 3600)
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.check_backup_freshness()

    assert result["status"] == "stale"
    assert result["age_seconds"] == 37 * 3600
    assert alerts[0][0] == "backup_export_stale"


def test_backup_freshness_rejects_invalid_manifest_even_when_stale(
    monkeypatch, tmp_path
):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    backup = export_dir / "ashare_backup_20261215_020000_000001.db"
    backup.write_bytes(b"old backup")
    backup.with_name(backup.name + ".sha256").write_text(
        "malformed manifest\n", encoding="ascii"
    )
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    monkeypatch.setattr(
        scheduler.time, "time", lambda: backup.stat().st_mtime + 37 * 3600
    )
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.check_backup_freshness()

    assert result["status"] == "corrupt"
    assert result["manifest_valid"] is False
    assert alerts[0][0] == "backup_export_integrity_failed"


def test_backup_freshness_alerts_when_manifest_is_missing(monkeypatch, tmp_path):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    backup = export_dir / "ashare_backup_20261218_020000_000002.db"
    backup.write_bytes(b"backup")
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.check_backup_freshness()

    assert result["status"] == "incomplete"
    assert alerts[0][0] == "backup_manifest_missing"



def test_backup_freshness_detects_checksum_mismatch(monkeypatch, tmp_path):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    backup = export_dir / "ashare_backup_20261218_020000_000003.db"
    backup.write_bytes(b"tampered")
    backup.with_name(backup.name + ".sha256").write_text(
        "0" * 64 + f"  {backup.name}\n", encoding="ascii"
    )
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    monkeypatch.setattr(scheduler.time, "time", lambda: backup.stat().st_mtime + 60)
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.check_backup_freshness()

    assert result["status"] == "corrupt"
    assert result["manifest_valid"] is False
    assert alerts[0][0] == "backup_export_integrity_failed"



def test_backup_freshness_rejects_sqlite_corruption_with_valid_manifest(
    monkeypatch, tmp_path
):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    backup = export_dir / "ashare_backup_20261218_020000_000004.db"
    backup.write_bytes(b"not a SQLite database")
    import hashlib
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    backup.with_name(backup.name + ".sha256").write_text(
        f"{digest}  {backup.name}\n", encoding="ascii"
    )
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    monkeypatch.setattr(scheduler.time, "time", lambda: backup.stat().st_mtime + 60)
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.check_backup_freshness()

    assert result["status"] == "corrupt"
    assert result["manifest_valid"] is True
    assert result["sqlite_integrity"] == "failed"
    assert result["sqlite_exception_type"] == "DatabaseError"
    assert alerts[0][0] == "backup_export_sqlite_integrity_failed"


def test_backup_freshness_reports_unverified_when_snapshot_check_is_unavailable(
    monkeypatch, tmp_path
):
    _, _, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    backup = export_dir / "ashare_backup_20261218_020000_000005.db"
    backup.write_bytes(b"backup bytes")
    import hashlib
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    backup.with_name(backup.name + ".sha256").write_text(
        f"{digest}  {backup.name}\n", encoding="ascii"
    )
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    import database_admin
    monkeypatch.setattr(
        database_admin, "verify_backup_snapshot",
        lambda path: {
            "manifest_valid": True,
            "reason": "snapshot_verification_failed",
            "sqlite_integrity": None,
            "sqlite_exception_type": "OSError",
        },
    )
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.check_backup_freshness()

    assert result["status"] == "unverified"
    assert result["manifest_valid"] is True
    assert result["verification_exception_type"] == "OSError"
    assert alerts[0][0] == "backup_export_verification_unavailable"


def test_scheduler_registers_backup_freshness_monitor():
    built = scheduler.build_scheduler()
    job = built.get_job("check_backup_freshness")
    assert job is not None
    assert job.max_instances == 1
    assert job.coalesce is True


def test_send_alert_deduplicates_same_event_and_details(monkeypatch):
    captured = []

    class FakeResponse:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, request, timeout):
            captured.append(request.data)
            return FakeResponse()

    monkeypatch.setenv("STOCK1_ALERT_WEBHOOK_URL", "https://alerts.example.invalid/hook")
    monkeypatch.setenv("STOCK1_ALERT_DEDUPE_SECONDS", "300")
    monkeypatch.setattr(scheduler, "build_opener", lambda *handlers: FakeOpener())
    scheduler._ALERT_LAST_SENT.clear()
    scheduler._ALERT_IN_FLIGHT.clear()

    details = {"task_id": "dedupe-task-1", "exception_type": "RuntimeError"}
    assert scheduler._send_alert("recovery_failed", "恢复失败", details)
    assert scheduler._send_alert("recovery_failed", "恢复失败", details)
    assert scheduler._send_alert(
        "recovery_failed", "恢复失败",
        {"task_id": "dedupe-task-2", "exception_type": "RuntimeError"},
    )

    assert len(captured) == 2


def test_send_alert_does_not_dedupe_failed_delivery(monkeypatch):
    attempts = []

    class FakeResponse:
        status = 503
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, request, timeout):
            attempts.append(request.data)
            return FakeResponse()

    monkeypatch.setenv("STOCK1_ALERT_WEBHOOK_URL", "https://alerts.example.invalid/hook")
    monkeypatch.setattr(scheduler, "build_opener", lambda *handlers: FakeOpener())
    scheduler._ALERT_LAST_SENT.clear()
    scheduler._ALERT_IN_FLIGHT.clear()

    assert not scheduler._send_alert("delivery_retry_test", "test")
    assert not scheduler._send_alert("delivery_retry_test", "test")
    assert len(attempts) == 2
    assert not scheduler._ALERT_IN_FLIGHT


def test_send_alert_clears_in_flight_when_payload_construction_fails(monkeypatch):
    monkeypatch.setenv(
        "STOCK1_ALERT_WEBHOOK_URL", "https://alerts.example.invalid/hook"
    )
    scheduler._ALERT_LAST_SENT.clear()
    scheduler._ALERT_IN_FLIGHT.clear()
    monkeypatch.setattr(
        scheduler, "now_shanghai_naive",
        lambda: (_ for _ in ()).throw(RuntimeError("clock failure")),
    )

    assert not scheduler._send_alert("payload_failure", "test")
    assert not scheduler._ALERT_IN_FLIGHT


def test_recover_stale_market_refreshes_does_not_expose_exception_text(monkeypatch):
    from ashare.data import market_refresh_service

    monkeypatch.setattr(scheduler, "now_shanghai_naive", lambda: __import__(
        "datetime"
    ).datetime(2026, 12, 18, 8, 0, 0))
    monkeypatch.setattr(
        scheduler, "_load_stale_refresh_task_ids",
        lambda after, stale_before, limit: [42] if after == 0 else [],
    )
    monkeypatch.setattr(
        market_refresh_service, "resume_market_refresh",
        lambda task_id: (_ for _ in ()).throw(
            RuntimeError("sensitive /private/path and SQL details")
        ),
    )
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append(details) or True,
    )

    result = scheduler.recover_stale_market_refreshes()

    assert result["failed"] == [{"task_id": 42, "exception_type": "RuntimeError"}]
    assert result["candidate_count"] == 1
    assert result["batch_count"] == 1
    assert result["batch_limit"] == 20
    assert "sensitive" not in repr(result)
    assert alerts == [{"task_id": 42, "exception_type": "RuntimeError"}]


def test_recovery_keyset_pagination_does_not_starve_later_stale_tasks(monkeypatch):
    from ashare.data import market_refresh_service

    pages = {
        0: list(range(1, 21)),
        20: list(range(21, 41)),
        40: list(range(41, 46)),
    }
    cursors = []
    def load_page(after, stale_before, limit):
        cursors.append((after, limit))
        return pages.get(after, [])

    resumed = []
    def resume(task_id):
        resumed.append(task_id)
        if task_id == 3:
            raise RuntimeError("transient recovery failure")
        return {"task_id": task_id, "status": "completed"}

    monkeypatch.setattr(scheduler, "_load_stale_refresh_task_ids", load_page)
    monkeypatch.setattr(market_refresh_service, "resume_market_refresh", resume)
    monkeypatch.setattr(scheduler, "_send_alert", lambda *args, **kwargs: True)

    result = scheduler.recover_stale_market_refreshes()

    assert cursors == [(0, 20), (20, 20), (40, 20), (45, 20)]
    assert resumed == list(range(1, 46))
    assert result["candidate_count"] == 45
    assert result["batch_count"] == 3
    assert result["batch_limit"] == 20
    assert result["failed"] == [{"task_id": 3, "exception_type": "RuntimeError"}]
    assert len(result["resumed"]) == 44




def test_stale_refresh_id_loader_uses_ordered_bounded_keyset_pages(
    monkeypatch,
):
    from datetime import datetime
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from ashare import database

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", factory)
    stale_before = datetime(2026, 12, 18, 8, 0, 0)
    session = factory()
    try:
        session.add_all([
            database.CollectTask(
                id=1, task_type="market_refresh", source="baostock",
                status="running", heartbeat_at=datetime(2026, 12, 17, 8, 0),
            ),
            database.CollectTask(
                id=2, task_type="market_refresh", source="baostock",
                status="resuming", heartbeat_at=None,
            ),
            database.CollectTask(
                id=3, task_type="market_refresh", source="baostock",
                status="running", heartbeat_at=datetime(2026, 12, 17, 9, 0),
            ),
            database.CollectTask(
                id=4, task_type="daily", source="baostock",
                status="running", heartbeat_at=datetime(2026, 12, 17, 9, 0),
            ),
            database.CollectTask(
                id=5, task_type="market_refresh", source="baostock",
                status="running", heartbeat_at=datetime(2026, 12, 18, 8, 1),
            ),
        ])
        session.commit()
    finally:
        session.close()

    try:
        first = scheduler._load_stale_refresh_task_ids(0, stale_before, 2)
        second = scheduler._load_stale_refresh_task_ids(2, stale_before, 2)
        final = scheduler._load_stale_refresh_task_ids(3, stale_before, 2)
        assert first == [1, 2]
        assert second == [3]
        assert final == []
    finally:
        database.Base.metadata.drop_all(engine)
        engine.dispose()


def test_backup_retention_only_removes_expired_matching_regular_files(
    monkeypatch, tmp_path
):
    import time

    _, backup_dir, _ = _prepare_backup_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("STOCK1_BACKUP_RETENTION_DAYS", "1")

    current = backup_dir / "ashare_backup_current.db"
    current.write_bytes(b"current backup")
    expired = backup_dir / "ashare_backup_expired.db"
    expired.write_bytes(b"expired backup")
    expired_manifest = expired.with_name(expired.name + ".sha256")
    _write_backup_manifest(expired)
    old_time = time.time() - 3 * 86400
    os.utime(expired, (old_time, old_time))
    os.utime(expired_manifest, (old_time, old_time))

    unrelated = backup_dir / "important.db"
    unrelated.write_bytes(b"keep this file")

    monkeypatch.setattr(
        database_admin, "backup_database", lambda source, target: current
    )
    monkeypatch.setattr(
        database_admin,
        "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )

    result = scheduler.run_database_backup_job()

    assert result["expired_backups_removed"] == 1
    assert not expired.exists()
    assert not expired_manifest.exists()
    assert current.exists()
    assert unrelated.read_bytes() == b"keep this file"


def test_backup_job_logs_filenames_without_absolute_storage_paths(
    monkeypatch, tmp_path, caplog
):
    import logging

    _, backup_dir, _ = _prepare_backup_environment(monkeypatch, tmp_path)
    backup = backup_dir / "ashare_backup_20261218_020000_000099.db"
    backup.write_bytes(b"verified backup")
    monkeypatch.setattr(
        database_admin, "backup_database", lambda source, target: backup
    )
    monkeypatch.setattr(
        database_admin,
        "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )

    with caplog.at_level(logging.INFO, logger="stock1.scheduler"):
        scheduler.run_database_backup_job()

    record = next(
        record for record in caplog.records
        if record.getMessage() == "database_backup_finished"
    )
    assert record.backup_filename == backup.name
    assert str(backup_dir) not in repr(record.__dict__)


def test_scheduler_drains_running_jobs_and_restores_signal_on_start_error(
    monkeypatch,
):
    lock = object()
    released = []
    installed_handlers = []

    class FakeScheduler:
        running = True
        def get_jobs(self):
            return []
        def start(self):
            raise RuntimeError("scheduler loop failed")
        def shutdown(self, wait=True):
            self.running = False
            self.wait = wait

    fake = FakeScheduler()
    monkeypatch.setenv("STOCK1_SCHEDULER_ENABLED", "true")
    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr(scheduler, "_acquire_scheduler_lock", lambda: lock)
    monkeypatch.setattr(scheduler, "_release_scheduler_lock", lambda stream: released.append(stream))
    monkeypatch.setattr(scheduler, "recover_stale_market_refreshes", lambda: {})
    monkeypatch.setattr(scheduler, "build_scheduler", lambda: fake)
    monkeypatch.setattr(scheduler.signal, "getsignal", lambda signum: "previous-handler")
    monkeypatch.setattr(scheduler.signal, "signal", lambda signum, handler: installed_handlers.append((signum, handler)))

    with pytest.raises(RuntimeError, match="scheduler loop failed"):
        scheduler.main([])

    assert fake.running is False
    assert fake.wait is True
    assert released == [lock]
    assert installed_handlers[-1] == (scheduler.signal.SIGTERM, "previous-handler")


def test_backup_export_failure_preserves_expired_recovery_points(
    monkeypatch, tmp_path
):
    import time

    _, backup_dir, export_dir = _prepare_backup_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("STOCK1_BACKUP_RETENTION_DAYS", "1")

    new_backup = backup_dir / "ashare_backup_current.db"
    new_backup.write_bytes(b"new backup")
    expired_local = backup_dir / "ashare_backup_expired.db"
    expired_local.write_bytes(b"old local recovery point")
    expired_local_manifest = expired_local.with_name(expired_local.name + ".sha256")
    expired_local_manifest.write_text("old local manifest", encoding="ascii")

    expired_export = export_dir / expired_local.name
    expired_export.write_bytes(b"old external recovery point")
    expired_export_manifest = expired_export.with_name(expired_export.name + ".sha256")
    expired_export_manifest.write_text("old external manifest", encoding="ascii")

    old_timestamp = time.time() - 3 * 86400
    for path in (expired_local, expired_local_manifest, expired_export, expired_export_manifest):
        os.utime(path, (old_timestamp, old_timestamp))

    monkeypatch.setattr(
        database_admin, "backup_database", lambda source, target: new_backup
    )
    verification_calls = 0

    def verify(path):
        nonlocal verification_calls
        verification_calls += 1
        if verification_calls == 2:
            raise RuntimeError("external export verification failed")
        return {"integrity_check": "ok", "foreign_key_errors": 0}

    monkeypatch.setattr(database_admin, "verify_database", verify)

    with pytest.raises(RuntimeError, match="external export verification failed"):
        scheduler.run_database_backup_job()

    assert expired_local.exists()
    assert expired_local_manifest.exists()
    assert expired_export.exists()
    assert expired_export_manifest.exists()
    assert new_backup.exists()


def test_send_alert_suppresses_concurrent_duplicate_delivery(monkeypatch):
    import threading

    entered = threading.Event()
    release = threading.Event()
    requests = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class BlockingOpener:
        def open(self, request, timeout):
            requests.append(request.data)
            entered.set()
            assert release.wait(timeout=2)
            return FakeResponse()

    monkeypatch.setenv(
        "STOCK1_ALERT_WEBHOOK_URL", "https://alerts.example.invalid/hook"
    )
    monkeypatch.setenv("STOCK1_ALERT_DEDUPE_SECONDS", "300")
    monkeypatch.setattr(
        scheduler, "build_opener", lambda *handlers: BlockingOpener()
    )
    scheduler._ALERT_LAST_SENT.clear()
    scheduler._ALERT_IN_FLIGHT.clear()

    result = []
    worker = threading.Thread(
        target=lambda: result.append(
            scheduler._send_alert(
                "concurrent_failure", "failure", {"task_id": "same-task"}
            )
        )
    )
    worker.start()
    try:
        assert entered.wait(timeout=2)
        # The first request is still blocked inside the HTTP opener. The
        # second identical call must observe the in-flight reservation.
        assert scheduler._send_alert(
            "concurrent_failure", "failure", {"task_id": "same-task"}
        ) is False
        assert len(requests) == 1
    finally:
        release.set()
        worker.join(timeout=2)

    assert not worker.is_alive()
    assert result == [True]
    assert len(requests) == 1
    assert not scheduler._ALERT_IN_FLIGHT

def test_stale_refresh_recovery_keyset_pages_do_not_starve_later_tasks(monkeypatch):
    monkeypatch.setenv("STOCK1_RECOVERY_BATCH_SIZE", "2")
    pages = {
        0: [1, 2],
        2: [3, 4],
        4: [],
    }
    loaded = []
    resumed = []

    def load_page(after_task_id, stale_before, limit):
        loaded.append((after_task_id, limit))
        return pages[after_task_id]

    def resume(task_id):
        resumed.append(task_id)
        if task_id == 1:
            raise RuntimeError("provider payload must not leak")

        return {"task_id": task_id, "status": "completed"}

    monkeypatch.setattr(scheduler, "_load_stale_refresh_task_ids", load_page)
    monkeypatch.setattr(scheduler, "now_shanghai_naive", lambda: __import__("datetime").datetime(2026, 12, 18, 8, 0))
    monkeypatch.setattr(scheduler, "_send_alert", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        "ashare.data.market_refresh_service.resume_market_refresh", resume
    )

    result = scheduler.recover_stale_market_refreshes()

    assert loaded == [(0, 2), (2, 2), (4, 2)]
    assert resumed == [1, 2, 3, 4]
    assert result["candidate_count"] == 4
    assert result["batch_count"] == 2
    assert result["failed"] == [{"task_id": 1, "exception_type": "RuntimeError"}]
    assert result["resumed"] == [
        {"task_id": 2, "status": "completed"},
        {"task_id": 3, "status": "completed"},
        {"task_id": 4, "status": "completed"},
    ]


def test_backup_retention_never_deletes_symlinked_recovery_point(
    monkeypatch, tmp_path
):
    import time

    _, backup_dir, _ = _prepare_backup_environment(monkeypatch, tmp_path)
    monkeypatch.delenv("STOCK1_BACKUP_EXPORT_DIR", raising=False)
    monkeypatch.setenv("STOCK1_BACKUP_RETENTION_DAYS", "1")

    new_backup = backup_dir / "ashare_backup_current.db"
    new_backup.write_bytes(b"new verified backup")
    external_target = tmp_path / "external-recovery-point.db"
    external_target.write_bytes(b"keep external recovery point")
    linked_backup = backup_dir / "ashare_backup_linked.db"
    try:
        linked_backup.symlink_to(external_target)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    linked_manifest = linked_backup.with_name(linked_backup.name + ".sha256")
    linked_manifest.write_text("external manifest", encoding="ascii")
    old = time.time() - 3 * 86400
    os.utime(external_target, (old, old))
    os.utime(linked_manifest, (old, old))

    monkeypatch.setattr(
        database_admin, "backup_database", lambda source, target: new_backup
    )
    monkeypatch.setattr(
        database_admin, "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )

    result = scheduler.run_database_backup_job()

    assert result["expired_backups_removed"] == 0
    assert linked_backup.is_symlink()
    assert linked_manifest.exists()
    assert external_target.read_bytes() == b"keep external recovery point"


def test_scheduler_lock_rejects_hard_link_without_changing_target(monkeypatch, tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX hard-link behavior is required")

    target = tmp_path / "external-lock-target"
    target.write_bytes(b"external state")
    lock_path = tmp_path / "private" / "scheduler.lock"
    lock_path.parent.mkdir()
    try:
        os.link(target, lock_path)
    except (OSError, NotImplementedError):
        pytest.skip("hard links are unavailable")
    monkeypatch.setenv("STOCK1_SCHEDULER_LOCK_FILE", str(lock_path))

    with pytest.raises(RuntimeError, match="exactly one hard link"):
        scheduler._acquire_scheduler_lock()

    assert target.read_bytes() == b"external state"
    assert lock_path.read_bytes() == b"external state"
    assert target.stat().st_ino == lock_path.stat().st_ino
    assert target.stat().st_nlink == 2


def test_scheduler_lock_rejects_fifo_without_hanging(monkeypatch, tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs require POSIX")

    lock_path = tmp_path / "private" / "scheduler.lock"
    lock_path.parent.mkdir()
    os.mkfifo(lock_path)
    monkeypatch.setenv("STOCK1_SCHEDULER_LOCK_FILE", str(lock_path))

    with pytest.raises(RuntimeError, match="regular file"):
        scheduler._acquire_scheduler_lock()

    assert lock_path.exists()


def test_scheduler_lock_refuses_symlink_without_touching_target(monkeypatch, tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX no-follow open semantics are required")

    target = tmp_path / "external-lock-target"
    target.write_bytes(b"external state")
    lock_path = tmp_path / "private" / "scheduler.lock"
    lock_path.parent.mkdir()
    try:
        lock_path.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")
    monkeypatch.setenv("STOCK1_SCHEDULER_LOCK_FILE", str(lock_path))

    with pytest.raises(RuntimeError, match="symbolic link"):
        scheduler._acquire_scheduler_lock()

    assert lock_path.is_symlink()
    assert target.read_bytes() == b"external state"



def test_scheduler_lock_rejects_parent_symlink_swap_during_open(
    monkeypatch, tmp_path
):
    if os.name == "nt" or not hasattr(os, "O_NOFOLLOW"):
        pytest.skip("POSIX no-follow directory traversal is required")

    parent = tmp_path / "lock-parent"
    parent.mkdir()
    moved_parent = tmp_path / "lock-parent-original"
    external = tmp_path / "external-directory"
    external.mkdir()
    lock_path = parent / "scheduler.lock"
    original_open = os.open
    swapped = False

    def raced_open(path, flags, mode=0o777, **kwargs):
        nonlocal swapped
        if (
            not swapped
            and kwargs.get("dir_fd") is not None
            and path == parent.name
        ):
            parent.rename(moved_parent)
            parent.symlink_to(external, target_is_directory=True)
            swapped = True
        return original_open(path, flags, mode, **kwargs)

    monkeypatch.setenv("STOCK1_SCHEDULER_LOCK_FILE", str(lock_path))
    monkeypatch.setattr(scheduler.os, "open", raced_open)

    with pytest.raises(RuntimeError, match="parent directories"):
        scheduler._acquire_scheduler_lock()

    assert swapped
    assert parent.is_symlink()
    assert not (external / "scheduler.lock").exists()
    assert not (moved_parent / "scheduler.lock").exists()


@pytest.mark.parametrize("fail_on", [1, 2])
def test_backup_export_hardlink_publication_failure_fails_closed(
    monkeypatch, tmp_path, fail_on
):
    _, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    backup = backup_dir / "ashare_backup_20261217_020000_000006.db"
    backup.write_bytes(b"verified sqlite backup")
    monkeypatch.setattr(
        database_admin,
        "backup_database",
        lambda source, target: backup,
    )
    monkeypatch.setattr(
        database_admin,
        "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )
    real_link = scheduler.os.link
    calls = 0

    def fail_selected_link(source_path, destination_path, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == fail_on:
            raise OSError("simulated export hard-link publication failure")
        return real_link(source_path, destination_path, *args, **kwargs)

    monkeypatch.setattr(scheduler.os, "link", fail_selected_link)
    with pytest.raises(OSError, match="export hard-link publication failure"):
        scheduler.run_database_backup_job()

    exported = export_dir / backup.name
    manifest = exported.with_name(exported.name + ".sha256")
    if fail_on == 1:
        assert not exported.exists()
        assert not manifest.exists()
    else:
        assert exported.read_bytes() == backup.read_bytes()
        assert not manifest.exists()
    assert not list(export_dir.glob(".stock1-backup-export-*"))


def test_scheduler_database_path_rejects_symlink_before_resolving(monkeypatch, tmp_path):
    target = tmp_path / "real.db"
    target.write_bytes(b"database placeholder")
    linked = tmp_path / "linked.db"
    try:
        linked.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")

    monkeypatch.setattr(scheduler, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        scheduler, "get_config_value", lambda *_args, **_kwargs: "linked.db"
    )

    with pytest.raises(RuntimeError, match="不能是符号链接"):
        scheduler._database_path()

    assert linked.is_symlink()
    assert target.read_bytes() == b"database placeholder"


def test_backup_retention_preserves_expired_unverified_orphan_and_bad_manifest(
    monkeypatch, tmp_path
):
    import time

    _, backup_dir, _ = _prepare_backup_environment(monkeypatch, tmp_path)
    monkeypatch.delenv("STOCK1_BACKUP_EXPORT_DIR", raising=False)
    monkeypatch.setenv("STOCK1_BACKUP_RETENTION_DAYS", "1")

    current = backup_dir / "ashare_backup_current.db"
    current.write_bytes(b"new backup")

    orphan = backup_dir / "ashare_backup_orphan.db"
    orphan.write_bytes(b"crash orphan without manifest")
    malformed = backup_dir / "ashare_backup_malformed.db"
    malformed.write_bytes(b"artifact with invalid manifest")
    malformed.with_name(malformed.name + ".sha256").write_text(
        "not-a-valid-manifest\n", encoding="ascii"
    )

    old = time.time() - 3 * 86400
    for path in (orphan, malformed, malformed.with_name(malformed.name + ".sha256")):
        os.utime(path, (old, old))

    monkeypatch.setattr(
        database_admin, "backup_database", lambda source, target: current
    )
    monkeypatch.setattr(
        database_admin, "verify_database",
        lambda path: {"integrity_check": "ok", "foreign_key_errors": 0},
    )

    result = scheduler.run_database_backup_job()

    assert result["expired_backups_removed"] == 0
    assert orphan.exists()
    assert malformed.exists()
    assert malformed.with_name(malformed.name + ".sha256").exists()
    assert current.exists()


def test_backup_retention_preserves_expired_sqlite_corrupt_recovery_point(
    monkeypatch, tmp_path
):
    import time

    _, backup_dir, _ = _prepare_backup_environment(monkeypatch, tmp_path)
    monkeypatch.delenv("STOCK1_BACKUP_EXPORT_DIR", raising=False)
    monkeypatch.setenv("STOCK1_BACKUP_RETENTION_DAYS", "1")

    current = backup_dir / "ashare_backup_current.db"
    current.write_bytes(b"new backup")
    corrupt = backup_dir / "ashare_backup_corrupt.db"
    corrupt.write_bytes(b"not a valid sqlite database")
    _write_backup_manifest(corrupt)
    old = time.time() - 3 * 86400
    os.utime(corrupt, (old, old))
    os.utime(corrupt.with_name(corrupt.name + ".sha256"), (old, old))

    monkeypatch.setattr(
        database_admin, "backup_database", lambda source, target: current
    )

    def verify(path):
        if Path(path).read_bytes() == b"not a valid sqlite database":
            raise RuntimeError("integrity_check failed")
        return {"integrity": "ok", "foreign_key_violations": 0}

    monkeypatch.setattr(database_admin, "verify_database", verify)

    result = scheduler.run_database_backup_job()

    assert result["expired_backups_removed"] == 0
    assert corrupt.exists()
    assert corrupt.with_name(corrupt.name + ".sha256").exists()
    assert current.exists()


@pytest.mark.parametrize("directory_kind", ["local", "export"])
def test_backup_job_rejects_symlink_destination_directory(
    monkeypatch, tmp_path, directory_kind
):
    database, backup_dir, export_dir = _prepare_backup_environment(
        monkeypatch, tmp_path
    )
    real_directory = tmp_path / f"real-{directory_kind}"
    real_directory.mkdir()
    linked_directory = tmp_path / f"linked-{directory_kind}"
    try:
        linked_directory.symlink_to(real_directory, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"directory symlink creation unavailable: {exc}")

    backup_calls = []
    monkeypatch.setattr(
        database_admin, "backup_database",
        lambda *args: backup_calls.append(args),
    )
    if directory_kind == "local":
        monkeypatch.setenv("STOCK1_BACKUP_DIR", str(linked_directory))
    else:
        monkeypatch.setenv("STOCK1_BACKUP_EXPORT_DIR", str(linked_directory))

    with pytest.raises(RuntimeError, match="不能是符号链接"):
        scheduler.run_database_backup_job()

    assert backup_calls == []
    assert database.exists()
    assert real_directory.is_dir()
    assert list(real_directory.iterdir()) == []



def test_scheduler_lock_rejects_symlinked_parent_directory(
    monkeypatch, tmp_path
):
    real_directory = tmp_path / "real-lock-directory"
    real_directory.mkdir()
    linked_directory = tmp_path / "linked-lock-directory"
    try:
        linked_directory.symlink_to(real_directory, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")

    lock_path = linked_directory / "scheduler.lock"
    monkeypatch.setenv("STOCK1_SCHEDULER_LOCK_FILE", str(lock_path))

    with pytest.raises(RuntimeError, match="parent directories"):
        scheduler._acquire_scheduler_lock()

    assert linked_directory.is_symlink()
    assert not (real_directory / "scheduler.lock").exists()



def test_daily_price_limit_job_uses_latest_verified_qfq_bar_date(monkeypatch):
    from datetime import date
    from contextlib import contextmanager
    from sqlalchemy import func

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def scalar(self, statement):
            compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
            assert "adjust_type = 'qfq'" in compiled
            return date(2026, 12, 18)

    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr(scheduler, "now_shanghai_naive", lambda: __import__(
        "datetime"
    ).datetime(2026, 12, 19, 18, 0))
    monkeypatch.setattr("ashare.database.SessionLocal", FakeSession)
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "tushare")

    captured = {}

    def fake_refresh(day, *, bar_source):
        captured.update(day=day, bar_source=bar_source)
        return {
            "trade_date": day.isoformat(), "fetched": 5000,
            "saved": 5000, "unknown_status": 3,
        }

    monkeypatch.setattr(
        "ashare.data.tushare_price_limit_provider.fetch_and_store_daily_price_limits",
        fake_refresh,
    )
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda *args, **kwargs: alerts.append((args, kwargs)) or True,
    )

    result = scheduler.run_daily_price_limit_refresh_job()

    assert captured == {"day": date(2026, 12, 18), "bar_source": "baostock"}
    assert result["status"] == "completed"
    assert result["unknown_status"] == 3
    assert len(alerts) == 1


def test_daily_price_limit_job_defaults_to_free_baostock_provider(monkeypatch):
    from datetime import date

    class FakeSession:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def scalar(self, statement):
            return date(2026, 12, 18)

    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr(scheduler, "now_shanghai_naive", lambda: __import__(
        "datetime"
    ).datetime(2026, 12, 19, 18, 0))
    monkeypatch.setattr("ashare.database.SessionLocal", FakeSession)
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    monkeypatch.delenv("STOCK1_PRICE_LIMIT_PROVIDER", raising=False)

    captured = {}
    def fake_refresh(day):
        captured["day"] = day
        return {
            "trade_date": day.isoformat(), "source": "baostock_rule_v1",
            "fetched": 5000, "saved": 4900,
            "skipped": {"unknown_st_state": 10},
        }

    monkeypatch.setattr(
        "ashare.data.baostock_price_limit_provider.fetch_and_store_baostock_daily_price_limits",
        fake_refresh,
    )
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda *args, **kwargs: alerts.append((args, kwargs)) or True,
    )

    result = scheduler.run_daily_price_limit_refresh_job()
    assert captured == {"day": date(2026, 12, 18)}
    assert result["source"] == "baostock_rule_v1"
    assert result["unknown_status"] == 10
    assert len(alerts) == 1


def test_daily_price_limit_job_skips_when_no_verified_qfq_bars(monkeypatch):
    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def scalar(self, statement):
            return None

    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr("ashare.database.SessionLocal", FakeSession)
    result = scheduler.run_daily_price_limit_refresh_job()
    assert result == {
        "status": "skipped",
        "reason": "no_verified_qfq_bars",
    }


def test_stale_refresh_recovery_alerts_when_resumed_task_is_partial(monkeypatch):
    monkeypatch.setenv("STOCK1_RECOVERY_BATCH_SIZE", "5")
    monkeypatch.setattr(
        scheduler, "_load_stale_refresh_task_ids",
        lambda after_task_id, stale_before, limit: [17] if after_task_id == 0 else [],
    )
    monkeypatch.setattr(
        scheduler, "now_shanghai_naive",
        lambda: __import__("datetime").datetime(2026, 12, 19, 8, 0),
    )
    monkeypatch.setattr(
        "ashare.data.market_refresh_service.resume_market_refresh",
        lambda task_id: {
            "task_id": task_id,
            "status": "partial",
            "warnings": ["quality audit incomplete"],
        },
    )
    alerts = []
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.recover_stale_market_refreshes()

    assert result["resumed"] == [{"task_id": 17, "status": "partial"}]
    assert result["incomplete"] == [{
        "task_id": 17, "status": "partial", "warning_count": 1,
    }]
    assert result["failed"] == []
    assert alerts == [(
        "market_refresh_recovery_incomplete",
        {"task_id": 17, "status": "partial", "warning_count": 1},
    )]
