from __future__ import annotations

import pytest

import ashare.scheduler as scheduler


def test_v1_scheduler_preserves_market_refresh_and_backup_maintenance_jobs(monkeypatch):
    monkeypatch.setenv("STOCK1_SCHEDULER_HOUR", "16")
    monkeypatch.setenv("STOCK1_SCHEDULER_MINUTE", "30")
    monkeypatch.setenv("STOCK1_RECOVERY_INTERVAL_SECONDS", "60")

    built = scheduler.build_scheduler()

    assert {job.id for job in built.get_jobs()} == {
        "daily_market_refresh",
        "recover_stale_market_refreshes",
        "check_backup_freshness",
        "daily_database_backup",
    }


def test_backup_one_shot_holds_and_releases_process_lock(monkeypatch):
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
        scheduler, "run_database_backup_job",
        lambda: events.append("backup"),
    )

    assert scheduler.main(["--once", "backup"]) == 0
    assert events == ["lock", "backup", ("unlock", lock)]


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
