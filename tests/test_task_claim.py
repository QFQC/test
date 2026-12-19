from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import threading

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import ashare.data.collection_service as collection_service

from ashare.database import Base, CollectTask, now_shanghai_naive


@pytest.fixture
def claim_db(tmp_path, monkeypatch):
    db_path = tmp_path / "claim_test.db"

    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={
            "check_same_thread": False,
            "timeout": 30,
        },
    )

    Base.metadata.create_all(engine)

    TestSession = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    monkeypatch.setattr(
        collection_service,
        "SessionLocal",
        TestSession,
    )

    yield TestSession

    engine.dispose()


def create_task(
    TestSession,
    status,
    heartbeat_at=None,
):
    session = TestSession()

    try:
        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status=status,
            total_count=1,
            worker_id="old-worker",
            heartbeat_at=heartbeat_at,
            lease_version=3,
        )

        session.add(task)
        session.commit()

        return task.id

    finally:
        session.close()


def test_stale_running_task_can_be_claimed(claim_db):
    old_time = now_shanghai_naive() - timedelta(seconds=180)
    task_id = create_task(claim_db, "running", old_time)

    result = collection_service._claim_resume_task(
        task_id,
        "new-worker",
    )

    assert result is True

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.status == "resuming"
        assert task.worker_id == "new-worker"
        assert task.lease_version == 4
        assert task.heartbeat_at is not None

    finally:
        session.close()


def test_stale_resuming_task_can_be_claimed(claim_db):
    old_time = now_shanghai_naive() - timedelta(seconds=180)
    task_id = create_task(claim_db, "resuming", old_time)

    result = collection_service._claim_resume_task(
        task_id,
        "new-worker",
    )

    assert result is True

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.worker_id == "new-worker"
        assert task.lease_version == 4

    finally:
        session.close()


def test_fresh_running_task_cannot_be_claimed(claim_db):
    fresh_time = now_shanghai_naive() - timedelta(seconds=30)
    task_id = create_task(claim_db, "running", fresh_time)

    result = collection_service._claim_resume_task(
        task_id,
        "new-worker",
    )

    assert result is False

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.status == "running"
        assert task.worker_id == "old-worker"
        assert task.lease_version == 3

    finally:
        session.close()


def test_interrupted_task_can_be_claimed(claim_db):
    task_id = create_task(claim_db, "interrupted")

    result = collection_service._claim_resume_task(
        task_id,
        "new-worker",
    )

    assert result is True

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.status == "resuming"
        assert task.worker_id == "new-worker"
        assert task.lease_version == 4

    finally:
        session.close()


def test_completed_task_cannot_be_claimed(claim_db):
    task_id = create_task(claim_db, "completed")

    result = collection_service._claim_resume_task(
        task_id,
        "new-worker",
    )

    assert result is False



def test_concurrent_claim_only_one_worker_wins(claim_db):
    old_time = now_shanghai_naive() - timedelta(seconds=180)
    task_id = create_task(claim_db, "running", old_time)

    barrier = threading.Barrier(2)

    def claim(worker_id):
        barrier.wait(timeout=10)

        return collection_service._claim_resume_task(
            task_id,
            worker_id,
        )

    workers = ("worker-A", "worker-B")

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {
            worker_id: executor.submit(claim, worker_id)
            for worker_id in workers
        }

        results = {
            worker_id: future.result(timeout=40)
            for worker_id, future in futures.items()
        }

    # 必须只有一个 Worker 认领成功。
    winners = [
        worker_id
        for worker_id, success in results.items()
        if success
    ]
    losers = [
        worker_id
        for worker_id, success in results.items()
        if not success
    ]

    assert len(winners) == 1
    assert len(losers) == 1

    winner = winners[0]
    loser = losers[0]

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.status == "resuming"
        assert task.worker_id == winner
        assert task.lease_version == 4
        assert task.heartbeat_at is not None

    finally:
        session.close()

    # 获胜者必须拥有有效租约。
    session = claim_db()

    try:
        with session.begin():
            validate_task_lease(
                session,
                task_id,
                winner,
                4,
            )
    finally:
        session.close()

    # 失败者不能通过租约校验。
    session = claim_db()

    try:
        with pytest.raises(TaskLeaseLostError):
            with session.begin():
                validate_task_lease(
                    session,
                    task_id,
                    loser,
                    4,
                )
    finally:
        session.close()



from ashare.data.task_lease import validate_task_lease, TaskLeaseLostError


def test_running_task_with_missing_heartbeat_can_be_claimed(claim_db):
    task_id = create_task(claim_db, "running", None)

    result = collection_service._claim_resume_task(
        task_id,
        "new-worker",
    )

    assert result is True

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.worker_id == "new-worker"
        assert task.lease_version == 4
        assert task.heartbeat_at is not None

    finally:
        session.close()


def test_old_worker_lease_is_rejected_after_takeover(claim_db):
    old_time = now_shanghai_naive() - timedelta(seconds=180)
    task_id = create_task(claim_db, "running", old_time)

    assert collection_service._claim_resume_task(
        task_id,
        "new-worker",
    ) is True

    session = claim_db()

    try:
        with session.begin():
            with pytest.raises(TaskLeaseLostError):
                validate_task_lease(
                    session,
                    task_id,
                    "old-worker",
                    3,
                )

    finally:
        session.close()


def test_repeated_takeover_preserves_completed_items(claim_db):
    from ashare.database import CollectTaskItem

    TestSession = claim_db

    session = TestSession()

    try:
        old_time = now_shanghai_naive() - timedelta(seconds=180)

        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="running",
            total_count=4,
            worker_id="worker-A",
            heartbeat_at=old_time,
            lease_version=1,
        )

        session.add(task)
        session.flush()

        items = [
            CollectTaskItem(
                task_id=task.id,
                code="sh.600000",
                status="completed",
            ),
            CollectTaskItem(
                task_id=task.id,
                code="sz.000001",
                status="completed",
            ),
            CollectTaskItem(
                task_id=task.id,
                code="sh.600519",
                status="running",
            ),
            CollectTaskItem(
                task_id=task.id,
                code="sz.000858",
                status="pending",
            ),
        ]

        session.add_all(items)
        session.commit()

        task_id = task.id

    finally:
        session.close()

    # Worker B 第一次接管
    assert collection_service._claim_resume_task(
        task_id,
        "worker-B",
    ) is True

    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        version_b = task.lease_version

    finally:
        session.close()

    prepared_b = collection_service._prepare_resume_items(
        task_id,
        "worker-B",
        version_b,
    )

    assert prepared_b["codes"] == [
        "sh.600519",
        "sz.000858",
    ]

    # 模拟 Worker B 完成一只股票后崩溃
    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        task.heartbeat_at = (
            now_shanghai_naive() - timedelta(seconds=180)
        )

        running_item = session.query(CollectTaskItem).filter_by(
            task_id=task_id,
            code="sh.600519",
        ).one()

        running_item.status = "completed"
        session.commit()

    finally:
        session.close()

    # Worker C 第二次接管
    assert collection_service._claim_resume_task(
        task_id,
        "worker-C",
    ) is True

    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        version_c = task.lease_version

    finally:
        session.close()

    prepared_c = collection_service._prepare_resume_items(
        task_id,
        "worker-C",
        version_c,
    )

    assert prepared_c["codes"] == [
        "sz.000858",
    ]

    session = TestSession()

    try:
        items = {
            item.code: item.status
            for item in session.query(CollectTaskItem)
            .filter_by(task_id=task_id)
            .all()
        }

        assert items == {
            "sh.600000": "completed",
            "sz.000001": "completed",
            "sh.600519": "completed",
            "sz.000858": "pending",
        }

        task = session.get(CollectTask, task_id)

        assert task.worker_id == "worker-C"
        assert task.lease_version == 3

    finally:
        session.close()


def test_old_worker_cannot_prepare_resume_items_after_takeover(claim_db):
    from ashare.database import CollectTaskItem
    from ashare.data.task_lease import TaskLeaseLostError

    TestSession = claim_db
    old_time = now_shanghai_naive() - timedelta(seconds=180)

    session = TestSession()

    try:
        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="running",
            total_count=2,
            worker_id="worker-A",
            heartbeat_at=old_time,
            lease_version=1,
        )

        session.add(task)
        session.flush()

        session.add_all([
            CollectTaskItem(
                task_id=task.id,
                code="sh.600000",
                status="completed",
            ),
            CollectTaskItem(
                task_id=task.id,
                code="sz.000001",
                status="failed",
                error_message="原采集失败",
            ),
        ])

        session.commit()
        task_id = task.id

    finally:
        session.close()

    # Worker B 第一次接管。
    assert collection_service._claim_resume_task(
        task_id,
        "worker-B",
    ) is True

    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        version_b = task.lease_version
    finally:
        session.close()

    assert version_b == 2

    # 模拟 Worker B 的租约过期。
    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        task.heartbeat_at = (
            now_shanghai_naive() - timedelta(seconds=180)
        )
        session.commit()
    finally:
        session.close()

    # Worker C 第二次接管。
    assert collection_service._claim_resume_task(
        task_id,
        "worker-C",
    ) is True

    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        version_c = task.lease_version

        # 模拟 Worker C 已经完成一只股票。
        item = session.query(CollectTaskItem).filter_by(
            task_id=task_id,
            code="sz.000001",
        ).one()

        item.status = "completed"
        item.error_message = None
        session.commit()

    finally:
        session.close()

    assert version_c == 3

    # Worker B 使用旧租约，必须被拒绝。
    with pytest.raises(TaskLeaseLostError):
        collection_service._prepare_resume_items(
            task_id,
            "worker-B",
            version_b,
        )

    # 验证旧 Worker 没有修改 Worker C 的任务状态。
    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)

        assert task.worker_id == "worker-C"
        assert task.lease_version == 3

        items = {
            item.code: (item.status, item.error_message)
            for item in session.query(CollectTaskItem)
            .filter_by(task_id=task_id)
            .all()
        }

        assert items == {
            "sh.600000": ("completed", None),
            "sz.000001": ("completed", None),
        }

    finally:
        session.close()


def _heartbeat_with_test_session(
    TestSession,
    task_id,
    worker_id,
    lease_version,
):
    session = TestSession()

    try:
        with session.begin():
            return validate_task_lease(
                session,
                task_id,
                worker_id,
                lease_version,
            )
    except TaskLeaseLostError:
        return False
    finally:
        session.close()

def test_heartbeat_refreshes_lease_and_prevents_takeover(
    claim_db,
    monkeypatch,
):
    from ashare.data import task_lease

    monkeypatch.setattr(
        task_lease,
        "heartbeat_task",
        lambda task_id, worker_id, lease_version: (
            _heartbeat_with_test_session(
                claim_db,
                task_id,
                worker_id,
                lease_version,
            )
        ),
    )

    old_time = now_shanghai_naive() - timedelta(seconds=180)
    task_id = create_task(claim_db, "running", old_time)

    # 原 Worker 正常续租。
    assert _heartbeat_with_test_session(
        claim_db,
        task_id,
        "old-worker",
        3,
    ) is True

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.heartbeat_at > old_time
        refreshed_time = task.heartbeat_at

    finally:
        session.close()

    # 续租后，其他 Worker 不能接管。
    assert collection_service._claim_resume_task(
        task_id,
        "new-worker",
    ) is False

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.status == "running"
        assert task.worker_id == "old-worker"
        assert task.lease_version == 3
        assert task.heartbeat_at == refreshed_time

    finally:
        session.close()


def test_old_worker_heartbeat_fails_after_takeover(claim_db):
    old_time = now_shanghai_naive() - timedelta(seconds=180)
    task_id = create_task(claim_db, "running", old_time)

    # 新 Worker 接管任务。
    assert collection_service._claim_resume_task(
        task_id,
        "new-worker",
    ) is True

    # 旧 Worker 使用旧租约续租，必须失败。
    assert _heartbeat_with_test_session(
        claim_db,
        task_id,
        "old-worker",
        3,
    ) is False

    session = claim_db()

    try:
        task = session.get(CollectTask, task_id)

        assert task.status == "resuming"
        assert task.worker_id == "new-worker"
        assert task.lease_version == 4

    finally:
        session.close()
