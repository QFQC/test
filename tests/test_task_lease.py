
import pytest

from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
import threading

import ashare.data.task_lease as lease_module

from ashare.database import Base, CollectTask, now_shanghai_naive
from ashare.data.task_lease import (
    TaskLeaseLostError,
    TaskLeaseHeartbeat,
    validate_task_lease,
)



@pytest.fixture
def lease_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    Base.metadata.create_all(engine)

    TestSession = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    yield TestSession

    engine.dispose()


@pytest.fixture
def running_task(lease_db):
    session = lease_db()

    try:
        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="running",
            total_count=2,
            success_count=0,
            failed_count=0,
            worker_id="worker-A",
            heartbeat_at=now_shanghai_naive(),
            lease_version=1,
        )

        session.add(task)
        session.commit()

        return task.id

    finally:
        session.close()


def test_valid_worker_can_renew_lease(
    lease_db,
    running_task,
):
    session = lease_db()

    try:
        with session.begin():
            result = validate_task_lease(
                session,
                running_task,
                "worker-A",
                1,
            )

        task = session.get(CollectTask, running_task)

        assert result is True
        assert task.heartbeat_at is not None

    finally:
        session.close()


def test_wrong_worker_cannot_renew_lease(
    lease_db,
    running_task,
):
    session = lease_db()

    try:
        with pytest.raises(TaskLeaseLostError):
            with session.begin():
                validate_task_lease(
                    session,
                    running_task,
                    "worker-B",
                    1,
                )

    finally:
        session.close()


def test_old_lease_version_cannot_renew(
    lease_db,
    running_task,
):
    session = lease_db()

    try:
        # 模拟任务被新 Worker 接管
        with session.begin():
            session.execute(
                update(CollectTask)
                .where(CollectTask.id == running_task)
                .values(
                    worker_id="worker-B",
                    lease_version=2,
                )
            )

        # 旧 Worker 使用旧版本，必须失效
        with pytest.raises(TaskLeaseLostError):
            with session.begin():
                validate_task_lease(
                    session,
                    running_task,
                    "worker-A",
                    1,
                )

    finally:
        session.close()


def test_completed_task_cannot_renew_lease(
    lease_db,
    running_task,
):
    session = lease_db()

    try:
        with session.begin():
            session.execute(
                update(CollectTask)
                .where(CollectTask.id == running_task)
                .values(status="completed")
            )

        with pytest.raises(TaskLeaseLostError):
            with session.begin():
                validate_task_lease(
                    session,
                    running_task,
                    "worker-A",
                    1,
                )

    finally:
        session.close()


def test_heartbeat_runs_and_stops_normally(monkeypatch):
    """正常心跳可以执行，且后台线程能够退出。"""
    called = threading.Event()

    def fake_heartbeat(*args):
        called.set()
        return True

    monkeypatch.setattr(
        lease_module,
        "heartbeat_task",
        fake_heartbeat,
    )

    heartbeat = TaskLeaseHeartbeat(
        task_id=1,
        worker_id="worker-A",
        lease_version=1,
        interval=0.01,
    )

    heartbeat.start()

    try:
        assert called.wait(timeout=2)
    finally:
        assert heartbeat.stop() is True

    assert heartbeat._thread.is_alive() is False


def test_heartbeat_detects_lost_lease(monkeypatch):
    """心跳返回 False 时，必须识别租约失效。"""

    def fake_heartbeat(*args):
        return False

    monkeypatch.setattr(
        lease_module,
        "heartbeat_task",
        fake_heartbeat,
    )

    heartbeat = TaskLeaseHeartbeat(
        task_id=1,
        worker_id="worker-A",
        lease_version=1,
        interval=0.01,
    )

    heartbeat.start()

    try:
        assert heartbeat._lost_event.wait(timeout=2)

        with pytest.raises(TaskLeaseLostError):
            heartbeat.raise_if_lost()

    finally:
        assert heartbeat.stop() is True


def test_heartbeat_stops_after_consecutive_errors(monkeypatch):
    """连续两次心跳异常后，必须触发失效保护。"""
    call_count = 0
    second_call = threading.Event()

    def fake_heartbeat(*args):
        nonlocal call_count
        call_count += 1

        if call_count >= 2:
            second_call.set()

        raise RuntimeError("模拟数据库连接异常")

    monkeypatch.setattr(
        lease_module,
        "heartbeat_task",
        fake_heartbeat,
    )

    heartbeat = TaskLeaseHeartbeat(
        task_id=1,
        worker_id="worker-A",
        lease_version=1,
        interval=0.01,
        max_failures=2,
    )

    heartbeat.start()

    try:
        assert second_call.wait(timeout=2)
        assert heartbeat._lost_event.wait(timeout=2)

        with pytest.raises(TaskLeaseLostError):
            heartbeat.raise_if_lost()

    finally:
        assert heartbeat.stop() is True


def test_stop_interrupts_heartbeat_wait(monkeypatch):
    """停止信号应能立即中断心跳等待。"""
    import ashare.data.task_lease as task_lease

    monkeypatch.setattr(
        task_lease,
        "heartbeat_task",
        lambda *args: True,
    )

    heartbeat = task_lease.TaskLeaseHeartbeat(
        task_id=1,
        worker_id="worker-A",
        lease_version=1,
        interval=30,
    )

    heartbeat.start()

    assert heartbeat.stop() is True
    assert not heartbeat._thread.is_alive()


def test_stop_detects_stuck_heartbeat_thread(monkeypatch):
    """心跳请求卡住时，stop 必须识别线程未能退出。"""
    heartbeat_started = threading.Event()
    release_heartbeat = threading.Event()

    def fake_heartbeat(*args):
        heartbeat_started.set()
        release_heartbeat.wait(timeout=15)
        return True

    monkeypatch.setattr(
        lease_module,
        "heartbeat_task",
        fake_heartbeat,
    )

    heartbeat = TaskLeaseHeartbeat(
        task_id=1,
        worker_id="worker-A",
        lease_version=1,
        interval=0.01,
    )

    heartbeat.start()

    try:
        assert heartbeat_started.wait(timeout=2)

        # stop 的 join 超时时间至少为 10 秒。
        assert heartbeat.stop() is False

        with pytest.raises(TaskLeaseLostError):
            heartbeat.raise_if_lost()

    finally:
        # 释放模拟中的阻塞请求，避免遗留后台线程。
        release_heartbeat.set()
        heartbeat._thread.join(timeout=2)

    assert not heartbeat._thread.is_alive()


def test_heartbeat_recovers_after_transient_error(monkeypatch):
    """心跳成功后应清零连续失败次数。"""
    call_count = 0
    fourth_call_started = threading.Event()
    release_fourth_call = threading.Event()

    def fake_heartbeat(*args):
        nonlocal call_count
        call_count += 1

        if call_count == 1:
            raise RuntimeError("temporary database error")

        if call_count == 2:
            return True

        if call_count == 3:
            raise RuntimeError("temporary database error")

        if call_count == 4:
            fourth_call_started.set()
            release_fourth_call.wait(timeout=5)
            raise RuntimeError("database error again")

        return True

    monkeypatch.setattr(
        lease_module,
        "heartbeat_task",
        fake_heartbeat,
    )

    heartbeat = TaskLeaseHeartbeat(
        task_id=1,
        worker_id="worker-A",
        lease_version=1,
        interval=0.01,
        max_failures=2,
    )

    heartbeat.start()

    try:
        assert fourth_call_started.wait(timeout=3)

        # 前三次调用中有一次成功，因此当前只有一次连续失败。
        assert heartbeat._lost_event.is_set() is False

        release_fourth_call.set()

        assert heartbeat._lost_event.wait(timeout=3)

        with pytest.raises(TaskLeaseLostError):
            heartbeat.raise_if_lost()

    finally:
        release_fourth_call.set()
        assert heartbeat.stop() is True



@pytest.mark.parametrize("interval", [0, -1, float("inf"), float("nan"), True])
def test_heartbeat_rejects_invalid_intervals(interval):
    with pytest.raises(ValueError, match="心跳间隔"):
        TaskLeaseHeartbeat(1, "worker-A", 1, interval=interval)


@pytest.mark.parametrize("max_failures", [0, -1, 1.5, True])
def test_heartbeat_rejects_invalid_failure_threshold(max_failures):
    with pytest.raises(ValueError, match="连续心跳失败次数"):
        TaskLeaseHeartbeat(
            1, "worker-A", 1, interval=1, max_failures=max_failures
        )


def test_heartbeat_context_exit_raises_if_lease_lost_during_final_operation(
    monkeypatch,
):
    monkeypatch.setattr(
        lease_module, "heartbeat_task", lambda *args: False
    )
    heartbeat = TaskLeaseHeartbeat(
        1, "worker-A", 1, interval=0.01
    )

    with pytest.raises(TaskLeaseLostError, match="任务租约已被其他执行器接管"):
        with heartbeat:
            assert heartbeat._lost_event.wait(timeout=2)


def test_heartbeat_redacts_database_exception_details(monkeypatch):
    import pytest
    from ashare.data import task_lease

    secret = "postgresql://operator:private-password@db.internal/stock"
    monkeypatch.setattr(
        task_lease,
        "heartbeat_task",
        lambda *args: (_ for _ in ()).throw(RuntimeError(secret)),
    )
    heartbeat = task_lease.TaskLeaseHeartbeat(
        1, "worker", 1, interval=0.01, max_failures=1
    )
    heartbeat.start()
    try:
        assert heartbeat._lost_event.wait(timeout=2)
        with pytest.raises(task_lease.TaskLeaseLostError) as error:
            heartbeat.raise_if_lost()
        assert "RuntimeError" in str(error.value)
        assert secret not in str(error.value)
        assert "private-password" not in str(error.value)
        assert "db.internal" not in str(error.value)
    finally:
        heartbeat.stop()



def test_expired_worker_cannot_revive_its_lease(lease_db, running_task, monkeypatch):
    from datetime import timedelta

    stale_now = now_shanghai_naive()
    monkeypatch.setattr(lease_module, "now_shanghai_naive", lambda: stale_now)
    session = lease_db()
    try:
        with session.begin():
            session.execute(
                update(CollectTask)
                .where(CollectTask.id == running_task)
                .values(heartbeat_at=stale_now - timedelta(seconds=121))
            )

        with pytest.raises(TaskLeaseLostError, match="执行权已失效"):
            with session.begin():
                validate_task_lease(
                    session, running_task, "worker-A", 1
                )

        task = session.get(CollectTask, running_task)
        assert task.heartbeat_at == stale_now - timedelta(seconds=121)
    finally:
        session.close()
