from datetime import date, datetime, timezone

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
                heartbeat_at DATETIME, cancel_requested INTEGER NOT NULL DEFAULT 0, error_code TEXT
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


def test_admin_workspace_summary_includes_read_only_backtest_registry(tmp_path, monkeypatch, task_alert_store):
    import json

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    records = [
        {
            "run_id": "run-completed", "status": "completed",
            "created_at": "2026-12-21T08:00:00+00:00",
            "started_at": "2026-12-21T08:01:00+00:00",
            "finished_at": "2026-12-21T08:02:00+00:00",
            "config": {"strategy_name": "momentum"},
            "result": {"strategy_name": "momentum", "trade_count": 12,
                       "total_return": 0.08, "max_drawdown": 0.03},
            "error": None,
        },
        {
            "run_id": "run-failed", "status": "failed",
            "created_at": "2026-12-22T08:00:00+00:00",
            "config": {"strategy_name": "mean_reversion"},
            "result": None, "error": "protected diagnostic",
        },
    ]
    for record in records:
        (runs_dir / f"{record['run_id']}.json").write_text(
            json.dumps(record), encoding="utf-8",
        )
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))

    result = _endpoint()(user={"id": "admin-1", "role": "admin"}, limit=8)

    summary = result["tasks"]["backtests"]
    assert summary["status"] == "available"
    assert summary["status_counts"] == {"completed": 1, "failed": 1}
    assert summary["recent_completed"][0]["task_id"] == "run-completed"
    assert summary["recent_completed"][0]["trade_count"] == 12
    assert summary["failed"][0]["task_id"] == "run-failed"
    assert summary["failed"][0]["has_error"] is True
    assert "protected diagnostic" not in str(summary)
    assert not (tmp_path / "experiments").exists()
    assert not (tmp_path / "optimization_batches").exists()


def test_non_admin_workspace_summary_never_reads_global_backtest_registry(tmp_path, monkeypatch, task_alert_store):
    import json

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    (runs_dir / "private-run.json").write_text(json.dumps({
        "run_id": "private-run", "status": "completed", "config": {},
        "result": {}, "error": None,
    }), encoding="utf-8")
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))

    result = _endpoint()(user={"id": "u1", "role": "user"}, limit=8)

    assert result["tasks"]["backtests"]["status"] == "unavailable"
    assert result["tasks"]["backtests"]["reason"] == "admin_role_required"
    assert result["tasks"]["backtests"]["status_counts"] == {}


def test_admin_backtest_summary_fails_closed_when_any_registry_record_is_corrupt(tmp_path):
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    (runs_dir / "good.json").write_text(
        '{"run_id":"good","status":"completed"}', encoding="utf-8",
    )
    (runs_dir / "corrupt.json").write_text("{not-json", encoding="utf-8")

    result = api._backtest_task_summary(str(tmp_path), 8)

    assert result["status"] == "unavailable"
    assert result["status_counts"] == {}
    assert result["failed"] == []
    assert result["recent_completed"] == []


def test_training_summary_marks_mixed_timezone_heartbeat_stale():
    now = datetime(2026, 12, 22, 9, 0, 0)
    aware_heartbeat = datetime(2026, 12, 22, 8, 59, 0, tzinfo=timezone.utc)

    assert api._training_task_is_stale(
        status="running", heartbeat_at=aware_heartbeat, now=now,
    ) is True
    assert api._training_task_is_stale(
        status="running", heartbeat_at=now,
        now=aware_heartbeat,
    ) is True


def test_admin_backtest_summary_fails_closed_on_non_finite_metrics(tmp_path):
    import json

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    (runs_dir / "bad-metric.json").write_text(json.dumps({
        "run_id": "bad-metric", "status": "completed", "config": {},
        "result": {"trade_count": 2, "total_return": float("nan"),
                   "max_drawdown": 0.1},
        "error": None,
    }), encoding="utf-8")

    result = api._backtest_task_summary(str(tmp_path), 8)

    assert result["status"] == "unavailable"
    assert result["status_counts"] == {}
    assert result["recent_completed"] == []


@pytest.mark.parametrize("trade_count", [-1, 1.5, True])
def test_admin_backtest_summary_fails_closed_on_invalid_trade_count(tmp_path, trade_count):
    import json

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    (runs_dir / "bad-count.json").write_text(json.dumps({
        "run_id": "bad-count", "status": "completed", "config": {},
        "result": {"trade_count": trade_count}, "error": None,
    }), encoding="utf-8")

    result = api._backtest_task_summary(str(tmp_path), 8)

    assert result["status"] == "unavailable"
    assert result["status_counts"] == {}



def test_summary_marks_alerts_unavailable_for_noncanonical_read_flag(task_alert_store):
    with task_alert_store.begin() as conn:
        conn.execute(text(
            "UPDATE stock_price_alert_events SET is_read=2 WHERE id=1"
        ))

    result = _endpoint()(user={"id": "u1", "role": "user"}, limit=8)

    assert result["alerts"]["status"] == "unavailable"
    assert result["alerts"]["unread_count"] is None
    assert result["alerts"]["recent"] == []
    assert result["alerts"]["reason"] == "alert_event_data_invalid"


@pytest.mark.parametrize("field,value", [
    ("observed_price", "NaN"),
    ("target_price", "Infinity"),
    ("observed_price", "-1"),
    ("target_price", "0"),
])
def test_summary_marks_alerts_unavailable_for_invalid_event_prices(
    task_alert_store, field, value
):
    with task_alert_store.begin() as conn:
        conn.execute(text(
            f"UPDATE stock_price_alert_events SET {field}=:value WHERE id=1"
        ), {"value": value})

    result = _endpoint()(user={"id": "u1", "role": "user"}, limit=8)

    assert result["alerts"]["status"] == "unavailable"
    assert result["alerts"]["unread_count"] is None
    assert result["alerts"]["recent"] == []
    assert result["alerts"]["reason"] == "alert_event_data_invalid"

@pytest.mark.parametrize(
    "rows",
    [
        [{"status": "unknown", "n": 1}],
        [{"status": "running", "n": -1}],
        [{"status": "running", "n": True}],
        [{"status": "running", "n": 1.5}],
        [{"status": "running", "n": 1}, {"status": "running", "n": 2}],
        [{"status": None, "n": 1}],
    ],
)
def test_training_status_count_map_rejects_invalid_grouped_counts(rows):
    with pytest.raises(ValueError, match="invalid stock-pool training status count"):
        api._validated_training_status_counts(rows)


def test_training_status_count_map_accepts_only_known_nonnegative_integer_counts():
    assert api._validated_training_status_counts([
        {"status": "failed", "n": 2},
        {"status": "running", "n": 1},
        {"status": "succeeded", "n": 4},
    ]) == {"failed": 2, "running": 1, "succeeded": 4}



@pytest.mark.parametrize(
    "heartbeat_offset,expected_stale",
    [
        (-90, False),
        (-90.000001, True),
        (30, False),
        (30.000001, True),
    ],
)
def test_training_heartbeat_staleness_threshold_is_exact(
    heartbeat_offset, expected_stale,
):
    from datetime import timedelta

    now = datetime(2026, 12, 22, 9, 0, 0)
    heartbeat = now + timedelta(seconds=heartbeat_offset)

    assert api._training_task_is_stale(
        status="running", heartbeat_at=heartbeat, now=now,
    ) is expected_stale
