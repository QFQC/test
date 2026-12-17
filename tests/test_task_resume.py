from ashare.database import CollectLog
from ashare.database import SessionLocal, CollectTask, CollectTaskItem, CollectLog
from sqlalchemy.exc import SQLAlchemyError

from ashare.database import (
    CollectTask,
    SessionLocal,
)
from ashare.data.collection_service import _claim_resume_task


def test_claim_interrupted_task():
    session = SessionLocal()
    task_id = None

    try:
        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="interrupted",
            total_count=2,
            success_count=1,
            failed_count=0,
        )

        session.add(task)
        session.commit()
        task_id = task.id

    finally:
        session.close()

    try:
        # 绗竴娆¤棰嗘垚鍔?
        assert _claim_resume_task(task_id) is True

        # 绗簩娆¤棰嗗繀椤诲け璐?
        assert _claim_resume_task(task_id) is False

        session = SessionLocal()
        try:
            task = session.get(CollectTask, task_id)
            assert task.status == "resuming"
        finally:
            session.close()

    finally:
        session = SessionLocal()
        try:
            task = session.get(CollectTask, task_id)
            if task is not None:
                session.delete(task)
                session.commit()
        finally:
            session.close()


def test_completed_task_cannot_be_claimed():
    session = SessionLocal()
    task_id = None

    try:
        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="completed",
            total_count=1,
            success_count=1,
            failed_count=0,
        )

        session.add(task)
        session.commit()
        task_id = task.id

    finally:
        session.close()

    try:
        assert _claim_resume_task(task_id) is False
    finally:
        session = SessionLocal()
        try:
            task = session.get(CollectTask, task_id)
            if task is not None:
                session.delete(task)
                session.commit()
        finally:
            session.close()



from datetime import date
from unittest.mock import call, patch

import pandas as pd

from ashare.database import CollectTaskItem
from ashare.data.collection_service import resume_collect_task


def test_resume_skips_completed_and_no_data():
    session = SessionLocal()
    task_id = None

    try:
        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="interrupted",
            total_count=4,
            success_count=1,
            failed_count=0,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 15),
        )

        session.add(task)
        session.flush()
        task_id = task.id

        session.add_all([
            CollectTaskItem(
                task_id=task_id,
                code="sh.600000",
                status="completed",
            ),
            CollectTaskItem(
                task_id=task_id,
                code="sz.000001",
                status="no_data",
            ),
            CollectTaskItem(
                task_id=task_id,
                code="sh.600519",
                status="pending",
            ),
            CollectTaskItem(
                task_id=task_id,
                code="sz.000858",
                status="running",
            ),
        ])

        session.commit()

    finally:
        session.close()

    try:
        with patch(
            "ashare.data.collection_service.is_source_available",
            return_value=True,
        ), patch(
            "ashare.data.collection_service.BaostockProvider"
        ) as mock_provider:
            provider = (
                mock_provider.return_value.__enter__.return_value
            )
            provider.get_daily_history.return_value = pd.DataFrame()

            result = resume_collect_task(task_id)

            requested_codes = [
                call.kwargs["code"]
                for call in provider.get_daily_history.call_args_list
            ]

            assert requested_codes == [
                "sh.600519",
                "sz.000858",
            ]

            assert result["task_id"] == task_id
            assert result["status"] == "completed"

        session = SessionLocal()

        try:
            items = (
                session.query(CollectTaskItem)
                .filter_by(task_id=task_id)
                .order_by(CollectTaskItem.id)
                .all()
            )

            assert items[0].status == "completed"
            assert items[1].status == "no_data"
            assert items[2].status == "no_data"
            assert items[3].status == "no_data"

        finally:
            session.close()

    finally:
        session = SessionLocal()

        try:
            session.query(CollectTaskItem).filter_by(
                task_id=task_id
            ).delete(synchronize_session=False)

            session.query(CollectLog).filter_by(
                task_id=task_id
            ).delete(synchronize_session=False)

            task = session.get(CollectTask, task_id)

            if task is not None:
                session.delete(task)

            session.commit()

        finally:
            session.close()


def test_resume_database_error_returns_interrupted():
    session = SessionLocal()
    task_id = None

    try:
        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="interrupted",
            total_count=2,
            success_count=0,
            failed_count=0,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 15),
        )

        session.add(task)
        session.flush()
        task_id = task.id

        session.add_all([
            CollectTaskItem(
                task_id=task_id,
                code="sh.600000",
                status="pending",
            ),
            CollectTaskItem(
                task_id=task_id,
                code="sz.000001",
                status="pending",
            ),
        ])

        session.commit()

    finally:
        session.close()

    try:
        with patch(
            "ashare.data.collection_service.is_source_available",
            return_value=True,
        ), patch(
            "ashare.data.collection_service.BaostockProvider"
        ) as mock_provider, patch(
            "ashare.data.collection_service._save_stock_result",
            side_effect=SQLAlchemyError("simulated database write failure"),
        ) as mock_save:

            provider = (
                mock_provider.return_value.__enter__.return_value
            )

            provider.get_daily_history.return_value = pd.DataFrame([
                {"close": 10.0}
            ])

            result = resume_collect_task(task_id)

            # 鍙姹傜涓€鍙偂绁紝鏁版嵁搴撴晠闅滃悗鍋滄鍚庣画璇锋眰
            requested_codes = [
                call.kwargs["code"]
                for call in provider.get_daily_history.call_args_list
            ]

            assert requested_codes == ["sh.600000"]
            assert mock_save.call_count == 1

            assert result["task_id"] == task_id
            assert result["status"] == "interrupted"

        session = SessionLocal()

        try:
            task = session.get(CollectTask, task_id)

            items = (
                session.query(CollectTaskItem)
                .filter_by(task_id=task_id)
                .order_by(CollectTaskItem.id)
                .all()
            )

            assert task.status == "interrupted"

            # 鏁版嵁搴撳啓鍏ュけ璐ョ殑鑲＄エ淇濈暀 running
            assert items[0].status == "running"

            # 灏氭湭澶勭悊鐨勮偂绁ㄤ粛鐒舵槸 pending
            assert items[1].status == "pending"

        finally:
            session.close()

    finally:
        session = SessionLocal()

        try:
            session.query(CollectTaskItem).filter_by(
                task_id=task_id
            ).delete(synchronize_session=False)

            session.query(CollectLog).filter_by(
                task_id=task_id
            ).delete(synchronize_session=False)

            task = session.get(CollectTask, task_id)

            if task is not None:
                session.delete(task)

            session.commit()

        finally:
            session.close()

