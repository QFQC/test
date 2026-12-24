from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import ashare.data.collection_service as collection_service

from ashare.database import (
    Base,
    CollectTask,
    CollectTaskItem,
    CollectLog,
    DataSource,
    DailyBar,
)
from ashare.data.task_lease import TaskLeaseLostError


@pytest.fixture
def state_db(monkeypatch):
    """使用独立内存 SQLite，完全隔离正式数据库。"""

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

    monkeypatch.setattr(
        collection_service,
        "SessionLocal",
        TestSession,
    )

    session = TestSession()

    try:
        source = DataSource(
            source="baostock",
            provider="Baostock",
            enabled=1,
            status="unknown",
        )

        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="running",
            total_count=1,
            success_count=0,
            failed_count=0,
            worker_id="worker-A",
            heartbeat_at=collection_service.now_shanghai_naive(),
            lease_version=1,
        )

        session.add_all([source, task])
        session.flush()

        item = CollectTaskItem(
            task_id=task.id,
            code="sh.600000",
            status="completed",
        )

        session.add(item)
        session.commit()

        task_id = task.id

    finally:
        session.close()

    yield TestSession, task_id

    engine.dispose()


def test_source_becomes_healthy_after_success(state_db):
    TestSession, task_id = state_db

    result = collection_service._refresh_task_summary(
        task_id,
        "worker-A",
        1,
        source_result={
            "source_failed": False,
            "database_failed": False,
            "fetched_count": 1,
            "error_messages": [],
        },
    )

    session = TestSession()

    try:
        source = session.get(DataSource, "baostock")
        logs = session.query(CollectLog).filter_by(
            task_id=task_id
        ).all()

        assert result["task_status"] == "completed"
        assert source.status == "healthy"
        assert source.last_success_at is not None
        assert source.cooldown_until is None
        assert len(logs) == 1
        assert logs[0].level == "INFO"

    finally:
        session.close()


def test_source_enters_cooldown_after_request_failure(state_db):
    TestSession, task_id = state_db

    before = datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)

    result = collection_service._refresh_task_summary(
        task_id,
        "worker-A",
        1,
        interrupted=True,
        source_result={
            "source_failed": True,
            "source_error": "模拟 Baostock 请求失败",
            "database_failed": False,
            "fetched_count": 0,
            "error_messages": ["模拟 Baostock 请求失败"],
        },
    )

    assert result["task_status"] == "interrupted"

    after = datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)

    session = TestSession()

    try:
        source = session.get(DataSource, "baostock")
        logs = session.query(CollectLog).filter_by(
            task_id=task_id
        ).all()

        assert source.status == "cooldown"
        assert source.cooldown_until is not None
        assert before + timedelta(seconds=1790) <= source.cooldown_until
        assert source.cooldown_until <= after + timedelta(seconds=1810)
        assert len(logs) == 1
        assert logs[0].level == "ERROR"

    finally:
        session.close()


def test_database_failure_does_not_change_source_state(state_db):
    TestSession, task_id = state_db

    original_cooldown = datetime(2026, 12, 16, 15, 0, 0)

    session = TestSession()

    try:
        source = session.get(DataSource, "baostock")
        source.status = "cooldown"
        source.cooldown_until = original_cooldown
        session.commit()

    finally:
        session.close()

    collection_service._refresh_task_summary(
        task_id,
        "worker-A",
        1,
        interrupted=True,
        source_result={
            "source_failed": False,
            "database_failed": True,
            "fetched_count": 1,
            "error_messages": ["模拟数据库写入失败"],
        },
    )

    session = TestSession()

    try:
        source = session.get(DataSource, "baostock")
        logs = session.query(CollectLog).filter_by(
            task_id=task_id
        ).all()

        assert source.status == "cooldown"
        assert source.cooldown_until == original_cooldown
        assert len(logs) == 0

    finally:
        session.close()


def test_lost_lease_cannot_change_source_or_write_log(state_db):
    TestSession, task_id = state_db

    # 模拟另一个 Worker 已经接管任务。
    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        task.worker_id = "worker-B"
        task.lease_version = 2
        session.commit()

    finally:
        session.close()

    with pytest.raises(TaskLeaseLostError):
        collection_service._refresh_task_summary(
            task_id,
            "worker-A",
            1,
            source_result={
                "source_failed": False,
                "database_failed": False,
                "fetched_count": 1,
                "error_messages": [],
            },
        )

    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        source = session.get(DataSource, "baostock")
        logs = session.query(CollectLog).filter_by(
            task_id=task_id
        ).all()

        assert task.worker_id == "worker-B"
        assert task.lease_version == 2
        assert task.status == "running"
        assert source.status == "unknown"
        assert source.last_success_at is None
        assert len(logs) == 0

    finally:
        session.close()

def test_failed_item_can_be_prepared_for_resume(state_db):
    TestSession, task_id = state_db

    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        item = session.query(CollectTaskItem).filter_by(
            task_id=task_id
        ).one()

        task.status = "resuming"
        task.worker_id = "worker-A"
        task.lease_version = 1
        item.status = "failed"
        item.error_message = "模拟行情请求失败"

        session.commit()

    finally:
        session.close()

    prepared = collection_service._prepare_resume_items(
        task_id,
        "worker-A",
        1,
    )

    assert prepared["codes"] == ["sh.600000"]

    session = TestSession()

    try:
        item = session.query(CollectTaskItem).filter_by(
            task_id=task_id
        ).one()

        assert item.status == "pending"
        assert item.error_message is None

    finally:
        session.close()


def test_resume_collect_task_retries_only_failed_items(
    state_db,
    monkeypatch,
):
    TestSession, task_id = state_db

    # 构造一个三只股票的中断任务。
    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)
        task.status = "interrupted"
        task.worker_id = None
        task.heartbeat_at = None
        task.lease_version = 1
        task.start_date = datetime(2026, 12, 15).date()
        task.end_date = datetime(2026, 12, 16).date()

        # 原有第一只股票：已完成。
        completed = session.query(CollectTaskItem).filter_by(
            task_id=task_id
        ).one()
        completed.status = "completed"
        completed.code = "sh.600000"

        # 第二只股票：查询成功，但没有行情。
        no_data = CollectTaskItem(
            task_id=task_id,
            code="sz.000001",
            status="no_data",
        )

        # 第三只股票：此前请求失败。
        failed = CollectTaskItem(
            task_id=task_id,
            code="sz.000002",
            status="failed",
            error_message="模拟行情请求失败",
        )

        session.add_all([no_data, failed])
        session.commit()

    finally:
        session.close()

    # 记录恢复时实际交给采集器的股票。
    processed_codes = []
    received_lease = {}

    # 数据源检查只做模拟。
    monkeypatch.setattr(
        collection_service,
        "is_source_available",
        lambda source: True,
    )

    # 模拟行情采集，但保留真实任务明细更新和租约验证。
    def fake_process_task_items(
        task_id,
        codes,
        start_date,
        end_date,
        worker_id,
        lease_version,
        adjust_type,
    ):
        processed_codes.extend(codes)
        received_lease["adjust_type"] = adjust_type

        received_lease["worker_id"] = worker_id
        received_lease["lease_version"] = lease_version

        assert start_date == "2026-12-15"
        assert end_date == "2026-12-16"

        for code in codes:
            collection_service._update_task_item(
                task_id,
                code,
                worker_id,
                lease_version,
                status="completed",
                fetched_count=100,
                inserted_count=100,
                updated_count=0,
                error_message=None,
                finished_at=datetime.now(),
            )

        return {
            "error_messages": [],
            "source_failed": False,
            "source_error": None,
            "database_failed": False,
            "fetched_count": len(codes),
        }

    monkeypatch.setattr(
        collection_service,
        "_process_task_items",
        fake_process_task_items,
    )

    # 执行真实恢复入口。
    result = collection_service.resume_collect_task(task_id)

    # 只重试失败股票。
    assert processed_codes == ["sz.000002"]

    # 恢复使用新的执行器身份和递增后的租约版本。
    assert received_lease["worker_id"] != "worker-A"
    assert received_lease["lease_version"] == 2
    assert received_lease["adjust_type"] == "qfq"

    # 检查最终任务状态和统计。
    assert result["status"] == "completed"
    assert result["total_count"] == 3
    assert result["success_count"] == 2
    assert result["failed_count"] == 0
    assert result["no_data_count"] == 1
    assert result["pending_count"] == 0
    assert result["fetched_count"] == 1

    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)

        items = {
            item.code: item
            for item in session.query(CollectTaskItem).filter_by(
                task_id=task_id
            ).all()
        }

        assert task.status == "completed"
        assert task.worker_id is None
        assert task.lease_version == 2

        assert items["sh.600000"].status == "completed"
        assert items["sz.000001"].status == "no_data"
        assert items["sz.000002"].status == "completed"

        # 任务结束后，旧租约不能继续写入。
        with pytest.raises(TaskLeaseLostError):
            collection_service._update_task_item(
                task_id,
                "sh.600000",
                "worker-A",
                1,
                status="failed",
            )

    finally:
        session.close()


def test_save_stock_result_rejects_old_worker_before_writing(state_db):
    """旧 Worker 租约失效后，不得写入行情或修改任务明细。"""
    TestSession, task_id = state_db

    # 模拟任务已经被 Worker B 接管。
    session = TestSession()

    try:
        with session.begin():
            task = session.get(CollectTask, task_id)
            task.worker_id = "worker-B"
            task.lease_version = 2
    finally:
        session.close()

    # 构造非空数据。租约验证失败时，不应该进入行情写入逻辑。
    df = pd.DataFrame([
        {"code": "sh.600000"}
    ])

    with pytest.raises(TaskLeaseLostError):
        collection_service._save_stock_result(
            task_id,
            "sh.600000",
            df,
            "worker-A",
            1,
        )

    # 验证正式写入没有发生。
    session = TestSession()

    try:
        task = session.get(CollectTask, task_id)

        item = session.query(CollectTaskItem).filter_by(
            task_id=task_id,
            code="sh.600000",
        ).one()

        bar_count = session.query(DailyBar).count()

        assert task.worker_id == "worker-B"
        assert task.lease_version == 2
        assert task.last_code is None

        assert bar_count == 0
        assert item.status == "completed"
        assert item.fetched_count == 0
        assert item.inserted_count == 0
        assert item.updated_count == 0

    finally:
        session.close()
