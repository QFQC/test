from __future__ import annotations

import os
import pytest

import ashare.scheduler as scheduler


def test_scheduler_registers_periodic_stale_task_recovery(monkeypatch):
    monkeypatch.setenv("STOCK1_RECOVERY_INTERVAL_SECONDS", "45")
    built = scheduler.build_scheduler()
    job = built.get_job("recover_stale_market_refreshes")
    assert job is not None
    assert job.trigger.interval.total_seconds() == 45
    assert job.max_instances == 1
    assert job.coalesce is True
    assert job.misfire_grace_time == 45
    assert {item.id for item in built.get_jobs()} == {
        "daily_market_refresh", "recover_stale_market_refreshes"
    }


@pytest.mark.parametrize("value", ["0", "14", "3601", "invalid"])
def test_scheduler_recovery_interval_rejects_out_of_bounds_values(
    monkeypatch, value
):
    monkeypatch.setenv("STOCK1_RECOVERY_INTERVAL_SECONDS", value)
    with pytest.raises(ValueError, match="STOCK1_RECOVERY_INTERVAL_SECONDS"):
        scheduler.build_scheduler()


def test_one_shot_market_refresh_holds_and_releases_process_lock(monkeypatch):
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
        scheduler, "run_market_refresh_job",
        lambda: events.append("job"),
    )

    assert scheduler.main(["--once", "market-refresh"]) == 0
    assert events == ["lock", "job", ("unlock", lock)]


def test_scheduler_rejects_legacy_backup_one_shot_command():
    with pytest.raises(SystemExit):
        scheduler.main(["--once", "backup"])


def test_one_shot_market_refresh_releases_lock_when_job_fails(monkeypatch):
    lock = object()
    released = []
    monkeypatch.setattr(scheduler, "_acquire_scheduler_lock", lambda: lock)
    monkeypatch.setattr(
        scheduler, "_release_scheduler_lock",
        lambda stream: released.append(stream),
    )

    def fail():
        raise RuntimeError("market refresh failed")

    monkeypatch.setattr(scheduler, "run_market_refresh_job", fail)
    with pytest.raises(RuntimeError, match="market refresh failed"):
        scheduler.main(["--once", "market-refresh"])
    assert released == [lock]

def test_scheduler_releases_lock_when_scheduler_build_fails(monkeypatch):
    lock = object()
    released = []
    monkeypatch.setenv("STOCK1_SCHEDULER_ENABLED", "true")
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
        "scheduled_job_failed", "定时任务执行失败", {"job_id": "daily_market_refresh"}
    )
    assert captured["url"].endswith("/secret-token")
    assert captured["method"] == "POST"
    assert captured["timeout"] == 3.0
    assert captured["payload"]["event"] == "scheduled_job_failed"
    assert captured["payload"]["details"] == {
        "job_id": "daily_market_refresh"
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
        exception=RuntimeError("failed"), job_id="daily_market_refresh"
    ))

    assert sent == [(
        "scheduled_job_failed",
        {"job_id": "daily_market_refresh", "exception_type": "RuntimeError"},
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





def test_recovery_keyset_pagination_does_not_starve_later_tasks_or_leak_errors(
    monkeypatch,
):
    from ashare.data import market_refresh_service

    monkeypatch.setenv("STOCK1_RECOVERY_BATCH_SIZE", "20")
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
            raise RuntimeError("sensitive database details")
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
    assert result["failed"] == [{
        "task_id": 3, "exception_type": "RuntimeError"
    }]
    assert "sensitive database details" not in repr(result)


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
    monkeypatch.setattr(
        scheduler, "_release_scheduler_lock", lambda stream: released.append(stream)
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

    with pytest.raises(RuntimeError, match="scheduler loop failed"):
        scheduler.main([])

    assert fake.running is False
    assert fake.wait is True
    assert released == [lock]
    assert installed_handlers[-1] == (
        scheduler.signal.SIGTERM, "previous-handler"
    )
