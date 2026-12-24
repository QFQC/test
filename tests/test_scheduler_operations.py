from __future__ import annotations

import os

import pytest
import ashare.scheduler as scheduler


def test_scheduled_jobs_are_single_instance_and_coalesce(monkeypatch):
    built = scheduler.build_scheduler()
    expected = {
        "daily_market_refresh",
        "recover_stale_market_refreshes",
        "model_lifecycle_rollout_monitor",
        "stock_pool_training_queue",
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



def test_market_refresh_job_refreshes_both_adjustment_types_and_alerts(monkeypatch):
    from ashare.data import market_refresh_service

    alerts = []
    captured_options = []
    created_count = {"value": 0}
    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr(
        "ashare.source_manager.is_source_available", lambda source: True
    )

    def create_parent(options):
        captured_options.append(dict(options))
        created_count["value"] += 1
        return {
            "task_id": f"parent-{created_count['value']}",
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
    assert [item["adjust_type"] for item in captured_options] == ["none", "qfq"]
    assert all(item["include_current_trade_day"] is True for item in captured_options)
    assert all(
        item["calendar_end_date"] == scheduler.now_shanghai_naive().date().isoformat()
        for item in captured_options
    )
    assert [item["adjust_type"] for item in result["task_results"]] == ["none", "qfq"]
    assert alerts == [
        (
            "market_refresh_incomplete",
            {
                "task_id": "parent-1",
                "adjust_type": "none",
                "status": "partial",
                "warning_count": 1,
            },
        ),
        (
            "market_refresh_incomplete",
            {
                "task_id": "parent-2",
                "adjust_type": "qfq",
                "status": "partial",
                "warning_count": 1,
            },
        ),
    ]


def test_market_refresh_job_defers_qfq_when_none_leaves_source_cooling(monkeypatch):
    from ashare.data import market_refresh_service

    alerts = []
    captured_options = []
    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    availability = iter((True, False))
    monkeypatch.setattr(
        "ashare.source_manager.is_source_available",
        lambda source: next(availability),
    )

    def create_parent(options):
        captured_options.append(dict(options))
        return {
            "task_id": "parent-none",
            "worker_id": "worker-1",
            "lease_version": 1,
        }

    monkeypatch.setattr(
        market_refresh_service, "create_market_refresh", create_parent
    )
    monkeypatch.setattr(
        market_refresh_service,
        "run_market_refresh",
        lambda *args: {"status": "completed", "warnings": []},
    )
    monkeypatch.setattr(
        scheduler, "_send_alert",
        lambda event, message, details=None: alerts.append((event, details)) or True,
    )

    result = scheduler.run_market_refresh_job()

    assert [item["adjust_type"] for item in captured_options] == ["none"]
    assert [item["adjust_type"] for item in result["task_results"]] == ["none"]
    assert result["status"] == "partial"
    assert "qfq" in result["warnings"][0]
    assert alerts == []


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


def test_stale_refresh_loader_retries_partial_parent_only_after_source_cooldown(
    monkeypatch,
):
    from datetime import timedelta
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
    now = scheduler.now_shanghai_naive()
    stale_before = now - timedelta(seconds=300)
    session = factory()
    try:
        session.add(database.DataSource(
            source="baostock",
            provider="baostock",
            enabled=1,
            status="healthy",
        ))
        retryable = database.CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="partial",
            failed_count=1,
            finished_at=now - timedelta(seconds=600),
        )
        warning_only = database.CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="partial",
            failed_count=0,
            finished_at=now - timedelta(seconds=600),
        )
        session.add_all([retryable, warning_only])
        session.commit()
        retryable_id = retryable.id
    finally:
        session.close()

    try:
        assert scheduler._load_stale_refresh_task_ids(
            0, stale_before, 10
        ) == [retryable_id]

        session = factory()
        try:
            source = session.get(database.DataSource, "baostock")
            source.cooldown_until = now + timedelta(seconds=1800)
            session.commit()
        finally:
            session.close()

        assert scheduler._load_stale_refresh_task_ids(
            0, stale_before, 10
        ) == []
    finally:
        database.Base.metadata.drop_all(engine)
        engine.dispose()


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



def test_model_lifecycle_monitor_job_is_periodic_and_bounded(monkeypatch):
    monkeypatch.setenv("STOCK1_MODEL_LIFECYCLE_MONITOR_SECONDS", "120")
    built = scheduler.build_scheduler()
    job = built.get_job("model_lifecycle_rollout_monitor")
    assert job is not None
    assert job.trigger.interval.total_seconds() == 120
    assert job.max_instances == 1
    assert job.coalesce is True


@pytest.mark.parametrize("value", ["59", "3601", "invalid"])
def test_model_lifecycle_monitor_interval_rejects_out_of_bounds(monkeypatch, value):
    monkeypatch.setenv("STOCK1_MODEL_LIFECYCLE_MONITOR_SECONDS", value)
    with pytest.raises(ValueError, match="STOCK1_MODEL_LIFECYCLE_MONITOR_SECONDS"):
        scheduler.build_scheduler()


def test_rollout_auto_execution_requires_price_limit_refresh(monkeypatch):
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED", "true")
    monkeypatch.delenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", raising=False)
    with pytest.raises(ValueError, match="PRICE_LIMIT_REFRESH_ENABLED"):
        scheduler.build_scheduler()


def test_rollout_auto_execution_is_scheduled_after_price_limit_refresh(monkeypatch):
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", "true")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED", "true")
    built = scheduler.build_scheduler()
    job = built.get_job("model_rollout_paper_execution")
    assert job is not None
    assert job.max_instances == 1
    assert job.coalesce is True


def test_model_lifecycle_startup_recovery_runs_monitor_before_scheduler_jobs(monkeypatch):
    from unittest.mock import Mock

    monitor = Mock(return_value={"monitored": 2, "rolled_back": 1, "promoted": 0})
    monkeypatch.setattr(scheduler, "run_model_lifecycle_monitor_job", monitor)

    result = scheduler.recover_model_lifecycle_at_startup()

    assert result == {"monitored": 2, "rolled_back": 1, "promoted": 0}
    monitor.assert_called_once_with()


def test_model_lifecycle_startup_recovery_alerts_and_returns_failure(monkeypatch):
    from unittest.mock import Mock

    monitor = Mock(side_effect=RuntimeError("db unavailable"))
    alert = Mock()
    monkeypatch.setattr(scheduler, "run_model_lifecycle_monitor_job", monitor)
    monkeypatch.setattr(scheduler, "_send_alert", alert)

    result = scheduler.recover_model_lifecycle_at_startup()

    assert result == {"status": "failed", "exception_type": "RuntimeError"}
    alert.assert_called_once()
    assert alert.call_args.args[0] == "model_lifecycle_recovery_startup_failed"
    assert alert.call_args.args[2] == {"exception_type": "RuntimeError"}


def test_model_lifecycle_monitor_job_alerts_on_promotion(monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monitor = Mock(return_value={"monitored": 1, "rolled_back": 0, "promoted": 1})
    monkeypatch.setattr("ashare.ml.model_lifecycle_monitor.monitor_model_rollouts", monitor)
    alert = Mock(return_value=True)
    monkeypatch.setattr(scheduler, "_send_alert", alert)
    result = scheduler.run_model_lifecycle_monitor_job()
    assert result["promoted"] == 1
    alert.assert_called_once()
    assert alert.call_args.args[0] == "model_rollout_auto_promoted"

def test_model_lifecycle_monitor_alerts_when_stale_order_cancellation_fails(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(scheduler, "assert_schema_migrated", lambda: None)
    monitor = Mock(return_value={
        "monitored": 1, "rolled_back": 1, "promoted": 0,
        "cancelled_orders": 0, "cancellation_failures": 2,
    })
    monkeypatch.setattr("ashare.ml.model_lifecycle_monitor.monitor_model_rollouts", monitor)
    alert = Mock(return_value=True)
    monkeypatch.setattr(scheduler, "_send_alert", alert)

    result = scheduler.run_model_lifecycle_monitor_job()

    assert result["cancellation_failures"] == 2
    events = [call.args[0] for call in alert.call_args_list]
    assert "model_rollout_auto_rollback" in events
    assert "model_rollout_order_cancellation_failed" in events
    assert alert.call_count == 2


def test_rollout_execution_job_alerts_on_candidate_local_failures(monkeypatch):
    import ashare.scheduler as scheduler_module

    result = {
        "rollouts": 2, "orders_created": 1, "fills": 0, "skipped": 0,
        "deferred": 0, "failed": 1,
        "failures": [{"owner_id": "owner-1", "candidate_version_id": 9,
                      "reason": "candidate artifact failed validation"}],
    }
    monkeypatch.setattr(scheduler_module, "assert_schema_migrated", lambda: None)
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_execution.run_shadow_paper_execution",
        lambda: result,
    )
    alerts = []
    monkeypatch.setattr(
        scheduler_module, "_send_alert",
        lambda *args: alerts.append(args),
    )

    assert scheduler_module.run_model_rollout_paper_execution_job() == result
    assert any(item[0] == "model_rollout_paper_execution_failed" for item in alerts)


def test_rollout_auto_execution_must_follow_market_and_price_limit_refresh(monkeypatch):
    monkeypatch.setenv("STOCK1_SCHEDULER_HOUR", "16")
    monkeypatch.setenv("STOCK1_SCHEDULER_MINUTE", "30")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", "true")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_HOUR", "17")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_MINUTE", "15")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR", "17")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE", "0")

    with pytest.raises(ValueError, match="必须晚于当日行情和涨跌停数据刷新时间"):
        scheduler.build_scheduler()


def test_rollout_auto_execution_accepts_schedule_after_refresh_jobs(monkeypatch):
    monkeypatch.setenv("STOCK1_SCHEDULER_HOUR", "16")
    monkeypatch.setenv("STOCK1_SCHEDULER_MINUTE", "30")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", "true")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_HOUR", "17")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_MINUTE", "15")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR", "17")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE", "45")

    built = scheduler.build_scheduler()
    assert built.get_job("daily_market_refresh") is not None
    assert built.get_job("daily_price_limit_refresh") is not None
    assert built.get_job("model_rollout_paper_execution") is not None


def test_rollout_auto_execution_must_follow_enabled_fundamental_refresh(monkeypatch):
    monkeypatch.setenv("STOCK1_SCHEDULER_HOUR", "16")
    monkeypatch.setenv("STOCK1_SCHEDULER_MINUTE", "30")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", "true")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_HOUR", "17")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_MINUTE", "15")
    monkeypatch.setenv("STOCK1_FUNDAMENTAL_REFRESH_ENABLED", "true")
    monkeypatch.setenv("STOCK1_FUNDAMENTAL_REFRESH_HOUR", "19")
    monkeypatch.setenv("STOCK1_FUNDAMENTAL_REFRESH_MINUTE", "0")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR", "18")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE", "0")

    with pytest.raises(ValueError, match="必须晚于当日财务数据刷新时间"):
        scheduler.build_scheduler()


def test_rollout_auto_execution_accepts_schedule_after_enabled_fundamental_refresh(monkeypatch):
    monkeypatch.setenv("STOCK1_SCHEDULER_HOUR", "16")
    monkeypatch.setenv("STOCK1_SCHEDULER_MINUTE", "30")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", "true")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_HOUR", "17")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_MINUTE", "15")
    monkeypatch.setenv("STOCK1_FUNDAMENTAL_REFRESH_ENABLED", "true")
    monkeypatch.setenv("STOCK1_FUNDAMENTAL_REFRESH_HOUR", "19")
    monkeypatch.setenv("STOCK1_FUNDAMENTAL_REFRESH_MINUTE", "0")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR", "19")
    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE", "15")

    built = scheduler.build_scheduler()
    assert built.get_job("daily_fundamental_refresh") is not None
    assert built.get_job("model_rollout_paper_execution") is not None


def test_price_alert_evaluation_is_separately_opt_in(monkeypatch):
    monkeypatch.delenv("STOCK1_PRICE_ALERT_EVALUATION_ENABLED", raising=False)
    assert "price_alert_rule_evaluation" not in {
        job.id for job in scheduler.build_scheduler().get_jobs()
    }

    monkeypatch.setenv("STOCK1_PRICE_ALERT_EVALUATION_ENABLED", "true")
    monkeypatch.setenv("STOCK1_PRICE_ALERT_EVALUATION_SECONDS", "180")
    enabled = scheduler.build_scheduler()
    job = enabled.get_job("price_alert_rule_evaluation")
    assert job is not None
    assert job.trigger.interval.total_seconds() == 180
    assert job.max_instances == 1
    assert job.coalesce is True

