
from unittest.mock import patch
from sqlalchemy.exc import SQLAlchemyError

import pandas as pd
import pytest

from ashare.database import (
    CollectTask,
    CollectTaskItem,
    CollectLog,
    SessionLocal,
)
from ashare.data.collection_service import collect_daily_bars


@pytest.fixture
def test_codes():
    return ["sh.600000", "sz.000001"]


def cleanup_task(task_id):
    """按外键依赖顺序清理测试任务及关联记录。"""
    session = SessionLocal()

    try:
        session.query(CollectLog).filter_by(
            task_id=task_id
        ).delete(synchronize_session=False)

        session.query(CollectTaskItem).filter_by(
            task_id=task_id
        ).delete(synchronize_session=False)

        task = session.get(CollectTask, task_id)

        if task is not None:
            session.delete(task)

        session.commit()

    except Exception:
        session.rollback()
        raise

    finally:
        session.close()


def test_task_creation_and_no_data(test_codes):
    """验证空行情数据能正确记录为 no_data。"""

    result = None

    try:
        with patch(
            "ashare.data.collection_service.is_source_available",
            return_value=True,
        ), patch(
            "ashare.data.collection_service.BaostockProvider"
        ) as mock_provider:

            provider = mock_provider.return_value.__enter__.return_value
            provider.get_daily_history.return_value = pd.DataFrame()

            result = collect_daily_bars(
                codes=test_codes,
                start_date="2026-12-01",
                end_date="2026-12-15",
            )

        session = SessionLocal()

        try:
            task = session.get(
                CollectTask,
                result["task_id"],
            )

            assert task is not None
            assert task.status == "completed"
            assert task.success_count == 0
            assert task.failed_count == 0

            items = (
                session.query(CollectTaskItem)
                .filter_by(task_id=task.id)
                .all()
            )

            assert len(items) == 2
            assert all(
                item.status == "no_data"
                for item in items
            )

        finally:
            session.close()

    finally:
        if result is not None:
            cleanup_task(result["task_id"])


def test_none_adjust_type_is_persisted_and_requested():
    result = None
    try:
        with patch(
            "ashare.data.collection_service.is_source_available",
            return_value=True,
        ), patch(
            "ashare.data.collection_service.BaostockProvider"
        ) as mock_provider:
            provider = mock_provider.return_value.__enter__.return_value
            provider.get_daily_history.return_value = pd.DataFrame()
            result = collect_daily_bars(
                codes=["sh.600000"],
                start_date="2026-12-15",
                end_date="2026-12-15",
                adjust_type="none",
            )

        session = SessionLocal()
        try:
            task = session.get(CollectTask, result["task_id"])
            assert task is not None
            assert task.adjust_type == "none"
            assert task.status == "completed"
        finally:
            session.close()

        assert provider.get_daily_history.call_args.kwargs["adjust_type"] == "none"
    finally:
        if result is not None:
            cleanup_task(result["task_id"])


def test_collect_daily_bars_rejects_unknown_adjust_type():
    with pytest.raises(ValueError, match="adjust_type"):
        collect_daily_bars(
            codes=["sh.600000"],
            start_date="2026-12-15",
            end_date="2026-12-15",
            adjust_type="invalid",
        )


def test_database_error_stops_collection(test_codes):
    """数据库写入失败时，必须停止后续股票采集。"""
    result = None

    mock_data = pd.DataFrame([{
        "code": "sh600000",
        "trade_date": "2026-12-15",
        "open": 10.0,
        "high": 10.5,
        "low": 9.8,
        "close": 10.2,
        "volume": 10000,
        "amount": 102000,
        "source": "baostock",
        "adjust_type": "qfq",
    }])

    try:
        with patch(
            "ashare.data.collection_service.is_source_available",
            return_value=True,
        ), patch(
            "ashare.data.collection_service.BaostockProvider"
        ) as mock_provider, patch(
            "ashare.data.collection_service.upsert_daily_bars",
            side_effect=SQLAlchemyError("模拟数据库写入故障"),
        ):
            provider = mock_provider.return_value.__enter__.return_value
            provider.get_daily_history.return_value = mock_data

            result = collect_daily_bars(
                codes=test_codes,
                start_date="2026-12-15",
                end_date="2026-12-15",
            )

            # 数据库故障后，不应请求第二只股票
            assert provider.get_daily_history.call_count == 1

        session = SessionLocal()
        try:
            task = session.get(CollectTask, result["task_id"])
            assert task is not None
            assert task.status == "interrupted"

            items = (
                session.query(CollectTaskItem)
                .filter_by(task_id=task.id)
                .order_by(CollectTaskItem.id)
                .all()
            )

            assert len(items) == 2
            assert items[0].status == "running"
            assert items[1].status == "pending"

        finally:
            session.close()

    finally:
        if result is not None:
            cleanup_task(result["task_id"])

