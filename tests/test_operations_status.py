from datetime import datetime
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from ashare.database import Base, CollectTask
from ashare.data import operations_status_service
from ashare.data.operations_status_service import summarize_refresh_operations


@pytest.fixture
def session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    value = sessionmaker(bind=engine)()
    try:
        yield value
    finally:
        value.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_refresh_operations_summary_reports_stale_active_heartbeat(session, monkeypatch):
    monkeypatch.setattr(
        operations_status_service,
        "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 8, 10),
    )
    session.add_all([
        CollectTask(
            task_type="market_refresh", source="baostock", status="running",
            heartbeat_at=datetime(2026, 12, 18, 8, 7),
        ),
        CollectTask(
            task_type="market_refresh", source="baostock", status="running",
            heartbeat_at=datetime(2026, 12, 18, 8, 9),
        ),
        CollectTask(
            task_type="market_refresh", source="baostock", status="resuming",
            heartbeat_at=None,
        ),
    ])
    session.commit()

    result = summarize_refresh_operations(session)

    assert result["active_stale_heartbeat_count"] == 1
    assert result["active_without_heartbeat_count"] == 1


def test_refresh_operations_summary_is_bounded_and_excludes_other_tasks(session):
    session.add_all([
        CollectTask(task_type="market_refresh", source="baostock", status="completed",
                    total_count=10, success_count=9, failed_count=1,
                    last_code="sh.600000", lease_version=2,
                    started_at=datetime(2026, 12, 18, 8, 0),
                    finished_at=datetime(2026, 12, 18, 8, 1)),
        CollectTask(task_type="market_refresh", source="baostock", status="running",
                    total_count=20, success_count=5, failed_count=0,
                    heartbeat_at=datetime(2026, 12, 18, 8, 5), lease_version=3),
        CollectTask(task_type="market_refresh", source="baostock", status="resuming",
                    total_count=20, success_count=5, failed_count=0,
                    heartbeat_at=None, lease_version=4),
        CollectTask(task_type="daily", source="baostock", status="failed"),
    ])
    session.commit()
    result = summarize_refresh_operations(session, recent_limit=2)
    assert result["status_counts"] == {"completed": 1, "running": 1, "resuming": 1}
    assert result["total_tasks"] == 3
    assert result["active_without_heartbeat_count"] == 1
    assert result["last_successful_at"] == "2026-12-18T08:01:00"
    assert len(result["recent"]) == 2
    assert result["recent"][0]["status"] == "resuming"
    assert result["recent"][0]["heartbeat_at"] is None
    assert result["recent"][1]["status"] == "running"
    assert result["recent"][1]["heartbeat_at"] == "2026-12-18T08:05:00"
    assert "error_message" not in result["recent"][0]


@pytest.mark.parametrize("limit", [0, -1, 51, True, 1.5])
def test_refresh_operations_summary_rejects_invalid_limit(session, limit):
    with pytest.raises(ValueError, match="recent_limit"):
        summarize_refresh_operations(session, recent_limit=limit)
