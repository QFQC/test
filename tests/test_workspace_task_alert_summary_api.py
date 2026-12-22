from datetime import date, datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, CollectTask
from ashare.data import workspace_task_alert_summary_api as api


@pytest.fixture
def task_alert_store(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[CollectTask.__table__])
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE stock_price_alert_events (
                id INTEGER PRIMARY KEY, owner_id TEXT NOT NULL, code TEXT NOT NULL,
                trade_date DATE, observed_price TEXT, target_price TEXT,
                is_read INTEGER NOT NULL, created_at DATETIME
            )
        """))
        conn.execute(text("""
            CREATE TABLE stock_pool_training_tasks (
                id INTEGER PRIMARY KEY, owner_id TEXT NOT NULL, status TEXT NOT NULL,
                source TEXT NOT NULL, stock_pool_id TEXT NOT NULL,
                start_date DATE NOT NULL, end_date DATE NOT NULL,
                created_at DATETIME, started_at DATETIME, finished_at DATETIME,
                heartbeat_at DATETIME, error_code TEXT
            )
        """))
        conn.execute(text("""
            INSERT INTO stock_pool_training_tasks
            (id,owner_id,status,source,stock_pool_id,start_date,end_date,created_at,started_at,heartbeat_at,error_code)
            VALUES
            (11,'u1','running','baostock','pool-a','2026-12-01','2026-12-21','2026-12-22 09:00:00','2026-12-22 09:00:00','2026-12-22 09:01:00',NULL),
            (12,'u2','failed','baostock','pool-b','2026-12-01','2026-12-21','2026-12-22 09:02:00','2026-12-22 09:02:00','2026-12-22 09:02:00','TRAINING_FAILED')
        """))
        conn.execute(text("""
            INSERT INTO stock_price_alert_events
            (id,owner_id,code,trade_date,observed_price,target_price,is_read,created_at)
            VALUES (1,'u1','sh600000','2026-12-21','10.5','10.0',0,'2026-12-22 09:00:00'),
                   (2,'u2','sh600001','2026-12-21','9.5','10.0',0,'2026-12-22 09:01:00')
        """))
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "SessionLocal", factory)
    session = factory()
    session.add_all([
        CollectTask(task_type="market_refresh", source="baostock", status="failed",
                    total_count=10, success_count=8, failed_count=2,
                    created_at=datetime(2026, 12, 22)),
        CollectTask(task_type="market_refresh", source="baostock", status="completed",
                    total_count=10, success_count=10, failed_count=0,
                    started_at=datetime(2026, 12, 21), finished_at=datetime(2026, 12, 21, 1),
                    created_at=datetime(2026, 12, 21)),
        CollectTask(task_type="fundamental", source="tushare", status="running",
                    total_count=5, success_count=2, failed_count=0,
                    created_at=datetime(2026, 12, 22)),
    ])
    session.commit()
    session.close()
    yield engine
    engine.dispose()


def _endpoint():
    router = api.build_router(lambda: {"id": "u1"})
    return next(route.endpoint for route in router.routes
                if route.path == "/api/v1/workspace/task-alert-summary")


def test_summary_returns_persisted_task_states_and_owner_alerts(task_alert_store):
    result = _endpoint()(user={"id": "u1", "role": "admin"}, limit=8)
    assert result["tasks"]["status_counts"]["failed"] == 1
    assert len(result["tasks"]["failed"]) == 1
    assert len(result["tasks"]["recent_completed"]) == 1
    assert result["tasks"]["status_counts"]["running"] == 1
    assert result["alerts"]["unread_count"] == 1
    assert [x["code"] for x in result["alerts"]["recent"]] == ["sh600000"]
    assert "training and backtest" in result["tasks"]["scope"]


def test_summary_degrades_explicitly_when_alert_table_is_absent(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[CollectTask.__table__])
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "SessionLocal", factory)
    result = _endpoint()(user={"id": "u1"}, limit=8)
    assert result["alerts"]["status"] == "unavailable"
    assert result["alerts"]["unread_count"] is None
    engine.dispose()



def test_summary_hides_global_collection_tasks_from_non_admin_users(task_alert_store):
    result = _endpoint()(user={"id": "u1", "role": "user"}, limit=8)

    assert result["tasks"]["status"] == "unavailable"
    assert result["tasks"]["reason"] == "admin_role_required"
    assert result["tasks"]["status_counts"] == {}
    assert result["tasks"]["failed"] == []
    assert result["alerts"]["status"] == "available"
    assert result["alerts"]["unread_count"] == 1



def test_summary_includes_only_owner_scoped_training_tasks(task_alert_store, monkeypatch):
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 9, 1, 30))
    result = _endpoint()(user={"id": "u1", "role": "user"}, limit=8)

    assert result["training"]["status"] == "available"
    assert result["training"]["status_counts"] == {"running": 1}
    assert len(result["training"]["active"]) == 1
    assert result["training"]["active"][0]["task_id"] == 11
    assert result["training"]["active"][0]["heartbeat_at"] == "2026-12-22T09:01:00"
    assert result["training"]["active"][0]["is_stale"] is False


def test_training_summary_marks_old_heartbeat_stale_without_mutating_status(task_alert_store, monkeypatch):
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 9, 3, 0))
    result = _endpoint()(user={"id": "u1", "role": "user"}, limit=8)

    task = result["training"]["active"][0]
    assert task["status"] == "running"
    assert task["is_stale"] is True
    assert task["heartbeat_at"] == "2026-12-22T09:01:00"


def test_training_summary_marks_future_heartbeat_as_invalid_liveness(task_alert_store, monkeypatch):
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 9, 0, 0))
    result = _endpoint()(user={"id": "u1", "role": "user"}, limit=8)
    task = result["training"]["active"][0]
    assert task["status"] == "running"
    assert task["is_stale"] is True


def test_training_summary_limits_each_status_independently(task_alert_store):
    with task_alert_store.begin() as conn:
        conn.execute(text("""
            INSERT INTO stock_pool_training_tasks
            (id,owner_id,status,source,stock_pool_id,start_date,end_date,created_at,started_at,heartbeat_at,error_code)
            VALUES (30,'u1','failed','baostock','pool-f','2026-12-01','2026-12-21',
                    '2026-12-01 09:00:00','2026-12-01 09:00:00','2026-12-01 09:00:00','TRAINING_FAILED')
        """))
        for task_id in range(40, 45):
            conn.execute(text("""
                INSERT INTO stock_pool_training_tasks
                (id,owner_id,status,source,stock_pool_id,start_date,end_date,created_at,started_at,heartbeat_at)
                VALUES (:id,'u1','running','baostock','pool-r','2026-12-01','2026-12-21',
                        '2026-12-22 09:00:00','2026-12-22 09:00:00','2026-12-22 09:00:00')
            """), {"id": task_id})

    result = _endpoint()(user={"id": "u1", "role": "user"}, limit=1)

    assert [item["task_id"] for item in result["training"]["failed"]] == [30]
    assert len(result["training"]["active"]) == 1
    assert result["training"]["active"][0]["task_id"] == 44
