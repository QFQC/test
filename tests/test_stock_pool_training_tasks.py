from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from ashare.database import Base, MYSQL_REQUIRED_MIGRATION_VERSIONS, PROJECT_ROOT, now_shanghai_naive

from fastapi.testclient import TestClient

import ashare.web as web
from ashare.ml import api as ml_api


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def one_or_none(self):
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        row = self.one_or_none()
        return next(iter(row.values())) if isinstance(row, dict) and row else row

    def scalar_one(self):
        value = self.scalar_one_or_none()
        if value is None:
            raise AssertionError('expected one scalar result')
        return value


class _Session:
    def __init__(self, calls, rows=None, lastrowid=17, rowcount=1):
        self.calls = calls
        self.rows = rows or []
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    class _Transaction:
        def __init__(self, owner):
            self.owner = owner
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False

    def begin(self):
        return self._Transaction(self)

    def execute(self, statement, params):
        self.calls.append((str(statement), params))
        sql = str(statement)
        if "SELECT id,status,source" in sql:
            return _Rows(self.rows)
        if "SELECT owner_id FROM stock_pool_training_tasks" in sql:
            return _Rows([{"owner_id": "owner-a"}])
        result = type("Result", (), {})()
        result.lastrowid = self.lastrowid
        result.rowcount = self.rowcount
        return result


def test_training_task_list_is_owner_scoped_and_returns_real_persisted_status(monkeypatch):
    calls = []
    rows = [{
        "id": 17, "status": "succeeded", "source": "baostock",
        "adjust_type": "qfq", "start_date": date(2025, 1, 1),
        "end_date": date(2025, 12, 31), "horizon": 5,
        "stock_pool_id": "a" * 16, "request_json": '{"codes":["sh600000","sz000001"]}',
        "result_json": '{"model_version":"v1","sample_counts":{"train":1200}}',
        "error_code": None, "created_at": datetime(2026, 12, 22, 9),
        "started_at": datetime(2026, 12, 22, 9),
        "finished_at": datetime(2026, 12, 22, 9, 1), "heartbeat_at": now_shanghai_naive(),
        "cancel_requested": False, "attempt_count": 1, "max_attempts": 3, "next_retry_at": None,
    }]
    monkeypatch.setattr(ml_api, "SessionLocal", lambda: _Session(calls, rows=rows))
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-a"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-a"}
    try:
        response = TestClient(web.app).get("/api/v1/models/stock-pool/training-tasks?limit=5")
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["items"][0]["status"] == "succeeded"
    assert payload["items"][0]["stock_count"] == 2
    assert payload["items"][0]["result"]["model_version"] == "v1"
    assert payload["items"][0]["is_stale"] is False
    assert payload["items"][0]["heartbeat_at"] is not None
    assert calls[0][1] == {"owner": "owner-a", "limit": 5}
    assert "WHERE owner_id=:owner" in calls[0][0]


def test_training_task_list_requires_authenticated_owner(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", "valid-test-api-key-with-at-least-32-characters")
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: (_ for _ in ()).throw(AssertionError("unauthenticated request must not query tasks")),
    )
    response = TestClient(web.app).get(
        "/api/v1/models/stock-pool/training-tasks",
        headers={"X-API-Key": "test-api-key"},
    )
    assert response.status_code == 401


def test_training_task_creation_persists_owner_scope_and_request_snapshot(monkeypatch):
    calls = []
    monkeypatch.setattr(ml_api, "SessionLocal", lambda: _Session(calls, lastrowid=23))
    payload = ml_api.StockPoolModelTrainRequest(
        codes=["sh600000", "sz000001"], start_date="2025-01-01",
        end_date="2025-12-31", horizon=10, source="baostock",
        adjust_type="qfq", minimum_samples=500,
    )
    task_id = ml_api._create_stock_pool_training_task(
        owner_id="owner-23", payload=payload, codes=payload.codes,
    )
    assert task_id == 23
    sql, params = calls[0]
    assert "INSERT INTO stock_pool_training_tasks" in sql
    assert params["owner"] == "owner-23"
    assert params["horizon"] == 10
    assert params["pool"] == ml_api.stock_pool_id(payload.codes, "owner-23")
    assert params["heartbeat"] == params["started"]
    assert '"minimum_samples":500' in params["request"]


def test_training_task_completion_is_terminal_and_stores_only_result_evidence(monkeypatch):
    calls = []
    monkeypatch.setattr(ml_api, "SessionLocal", lambda: _Session(calls, rowcount=1))
    ml_api._finish_stock_pool_training_task(
        task_id=23, status="succeeded",
        result={
            "model_version": "v1", "stock_pool_id": "a" * 16,
            "artifact_sha256": "b" * 64, "model_file": "private-path.json",
            "sample_counts": {"train": 1200},
        },
    )
    sql, params = calls[0]
    assert "WHERE id=:id AND status='running'" in sql
    assert params["status"] == "succeeded"
    assert '"artifact_sha256"' in params["result"]
    assert "model_file" not in params["result"]


def test_training_task_heartbeat_updates_only_running_rows(monkeypatch):
    calls = []
    monkeypatch.setattr(ml_api, "SessionLocal", lambda: _Session(calls, rowcount=1))
    assert ml_api._heartbeat_stock_pool_training_task(task_id=23) is True
    sql, params = calls[0]
    assert "SET heartbeat_at=:heartbeat" in sql
    assert "WHERE id=:id AND status='running'" in sql
    assert params["id"] == 23
    assert isinstance(params["heartbeat"], datetime)


def test_training_task_stale_flag_uses_heartbeat_age_without_mutating_status():
    now = datetime(2026, 12, 22, 10, 0)
    assert ml_api._stock_pool_training_task_is_stale(
        status="running", heartbeat_at=now - timedelta(seconds=91), now=now,
    ) is True
    assert ml_api._stock_pool_training_task_is_stale(
        status="running", heartbeat_at=now - timedelta(seconds=30), now=now,
    ) is False
    assert ml_api._stock_pool_training_task_is_stale(
        status="succeeded", heartbeat_at=now - timedelta(days=1), now=now,
    ) is False
    assert ml_api._stock_pool_training_task_is_stale(
        status="running", heartbeat_at=None, now=now,
    ) is True


def test_training_task_mysql_migration_matches_bootstrap_and_registry():
    migration = (PROJECT_ROOT / "sql" / "v1.3.0_stock_pool_training_tasks_mysql.sql").read_text(encoding="utf-8")
    bootstrap = (PROJECT_ROOT / "sql" / "v1.2.0_init_mysql.sql").read_text(encoding="utf-8")
    assert "stock_pool_training_tasks" in Base.metadata.tables
    assert "0033_v1_3_0_stock_pool_training_tasks" in MYSQL_REQUIRED_MIGRATION_VERSIONS
    assert "CREATE TABLE IF NOT EXISTS stock_pool_training_tasks" in migration
    assert "CREATE TABLE IF NOT EXISTS stock_pool_training_tasks" in bootstrap
    for column in ("owner_id", "request_json", "result_json", "error_code", "finished_at", "heartbeat_at"):
        assert column in migration
        assert column in bootstrap



def test_training_task_failure_audit_does_not_mask_original_exception(monkeypatch):
    def fail_audit(**_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(ml_api, "_finish_stock_pool_training_task", fail_audit)
    # The request handler keeps propagating its original training error while
    # the helper emits a protected diagnostic for the failed audit write.
    assert ml_api._record_stock_pool_training_failure(23, "ValueError") is None


def test_training_task_stale_flag_rejects_future_heartbeat_clock_skew():
    now = datetime(2026, 12, 22, 10, 0)
    assert ml_api._stock_pool_training_task_is_stale(
        status="running", heartbeat_at=now + timedelta(seconds=31), now=now,
    ) is True
    assert ml_api._stock_pool_training_task_is_stale(
        status="running", heartbeat_at=now + timedelta(seconds=10), now=now,
    ) is False


def test_training_task_list_preserves_task_when_snapshots_are_corrupt(monkeypatch):
    calls = []
    rows = [{
        "id": 29, "status": "failed", "source": "baostock",
        "adjust_type": "qfq", "start_date": date(2025, 1, 1),
        "end_date": date(2025, 12, 31), "horizon": 5,
        "stock_pool_id": "b" * 16, "request_json": "{broken",
        "result_json": "[]", "error_code": "TRAINING_FAILED",
        "created_at": datetime(2026, 12, 22, 9),
        "started_at": datetime(2026, 12, 22, 9),
        "finished_at": datetime(2026, 12, 22, 9, 1),
        "heartbeat_at": datetime(2026, 12, 22, 9, 1),
        "cancel_requested": False,
        "attempt_count": 1, "max_attempts": 3, "next_retry_at": None,
    }]
    monkeypatch.setattr(ml_api, "SessionLocal", lambda: _Session(calls, rows=rows))
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-a"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-a"}
    try:
        response = TestClient(web.app).get("/api/v1/models/stock-pool/training-tasks?limit=5")
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["id"] == 29
    assert item["status"] == "failed"
    assert item["request_integrity"] == "invalid"
    assert item["stock_count"] == 0
    assert item["result_integrity"] == "invalid"
    assert item["result"] is None


def test_training_task_success_requires_result_snapshot_before_database_write():
    try:
        ml_api._finish_stock_pool_training_task(task_id=1, status="succeeded", result=None)
    except ValueError as exc:
        assert "结果快照" in str(exc)
    else:
        raise AssertionError("success without a result snapshot must be rejected")


def test_training_task_failure_requires_bounded_error_code_before_database_write():
    for error_code in (None, "", "x" * 81):
        try:
            ml_api._finish_stock_pool_training_task(
                task_id=1, status="failed", error_code=error_code,
            )
        except ValueError as exc:
            assert "错误代码" in str(exc)
        else:
            raise AssertionError("invalid failure error code must be rejected")


def test_training_task_failure_cannot_persist_success_result_snapshot():
    try:
        ml_api._finish_stock_pool_training_task(
            task_id=1, status="failed", result={"model_version": "v1"},
            error_code="TRAINING_FAILED",
        )
    except ValueError as exc:
        assert "成功结果快照" in str(exc)
    else:
        raise AssertionError("failed task must not carry a success snapshot")


def test_training_task_list_hides_result_when_terminal_lifecycle_snapshot_is_inconsistent(monkeypatch):
    calls = []
    rows = [{
        "id": 31, "status": "succeeded", "source": "baostock",
        "adjust_type": "qfq", "start_date": date(2025, 1, 1),
        "end_date": date(2025, 12, 31), "horizon": 5,
        "stock_pool_id": "c" * 16,
        "request_json": '{"codes":["sh600000"]}',
        "result_json": '{"model_version":"v3","artifact_sha256":"' + "d" * 64 + '"}',
        "error_code": None, "created_at": datetime(2026, 12, 22, 9),
        "started_at": datetime(2026, 12, 22, 9),
        # A succeeded task without finished_at is an inconsistent terminal record.
        "finished_at": None, "heartbeat_at": datetime(2026, 12, 22, 9, 1),
        "cancel_requested": False, "attempt_count": 1, "max_attempts": 3, "next_retry_at": None,
    }]
    monkeypatch.setattr(ml_api, "SessionLocal", lambda: _Session(calls, rows=rows))
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-a"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-a"}
    try:
        response = TestClient(web.app).get("/api/v1/models/stock-pool/training-tasks")
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["status"] == "succeeded"
    assert item["task_integrity"] == "invalid"
    assert item["result_integrity"] == "invalid"
    assert item["result"] is None

@pytest.mark.parametrize(
    "result",
    [
        {},
        {"model_version": "v1", "stock_pool_id": "short", "artifact_sha256": "b" * 64, "sample_counts": {}},
        {"model_version": "v1", "stock_pool_id": "a" * 16, "artifact_sha256": "bad", "sample_counts": {}},
        {"model_version": "", "stock_pool_id": "a" * 16, "artifact_sha256": "b" * 64, "sample_counts": {}},
        {"model_version": "v1", "stock_pool_id": "a" * 16, "artifact_sha256": "b" * 64, "sample_counts": []},
    ],
)
def test_training_task_success_rejects_unverifiable_result_identity(result):
    with pytest.raises(ValueError, match="模型身份"):
        ml_api._finish_stock_pool_training_task(
            task_id=1, status="succeeded", result=result,
        )



@pytest.mark.parametrize(
    "sample_counts",
    [
        {},
        {"train": 0},
        {"train": -1},
        {"train": True},
        {"train": 1.5},
        {"train": 2**63},
        {"": 10},
    ],
)
def test_training_task_success_rejects_invalid_sample_count_values(sample_counts):
    with pytest.raises(ValueError, match="样本统计"):
        ml_api._finish_stock_pool_training_task(
            task_id=1, status="succeeded",
            result={
                "model_version": "v1", "stock_pool_id": "a" * 16,
                "artifact_sha256": "b" * 64, "sample_counts": sample_counts,
            },
        )


@pytest.mark.parametrize("task_id", [True, False, 0, -1, 2**63, "1", 1.0])
def test_training_task_terminal_update_rejects_invalid_task_id_before_database(
    task_id, monkeypatch,
):
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: pytest.fail("invalid task id must be rejected before database access"),
    )
    with pytest.raises(ValueError, match="任务 ID"):
        ml_api._finish_stock_pool_training_task(
            task_id=task_id, status="failed", error_code="TRAINING_FAILED",
        )


@pytest.mark.parametrize("task_id", [True, False, 0, -1, 2**63, "1", 1.0])
def test_training_task_heartbeat_rejects_invalid_task_id_before_database(
    task_id, monkeypatch,
):
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: pytest.fail("invalid task id must be rejected before database access"),
    )
    with pytest.raises(ValueError, match="任务 ID"):
        ml_api._heartbeat_stock_pool_training_task(task_id=task_id)


def test_training_task_terminal_update_rejects_non_string_status_before_database(
    monkeypatch,
):
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: pytest.fail("invalid status must be rejected before database access"),
    )
    with pytest.raises(ValueError, match="终态"):
        ml_api._finish_stock_pool_training_task(
            task_id=1, status=["failed"],
        )


def test_training_task_success_rejects_invalid_unicode_snapshot_before_database_write(monkeypatch):
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: pytest.fail("invalid snapshot must be rejected before database access"),
    )
    with pytest.raises(ValueError, match="无效 Unicode"):
        ml_api._finish_stock_pool_training_task(
            task_id=1,
            status="succeeded",
            result={
                "model_version": "v1", "stock_pool_id": "a" * 16,
                "artifact_sha256": "b" * 64, "sample_counts": {"train": 10},
                "validation_metrics": {"note": "\ud800"},
            },
        )


@pytest.mark.parametrize(
    "metrics",
    [
        {"score": float("nan")},
        {"score": float("inf")},
        {"score": object()},
    ],
)
def test_training_task_success_rejects_non_json_metrics_before_database_write(
    metrics, monkeypatch,
):
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: pytest.fail("invalid metrics must be rejected before database access"),
    )
    with pytest.raises(ValueError, match="快照"):
        ml_api._finish_stock_pool_training_task(
            task_id=1,
            status="succeeded",
            result={
                "model_version": "v1", "stock_pool_id": "a" * 16,
                "artifact_sha256": "b" * 64, "sample_counts": {"train": 10},
                "validation_metrics": metrics,
            },
        )


def test_training_task_success_rejects_oversized_snapshot_before_database_write(monkeypatch):
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: pytest.fail("oversized snapshot must be rejected before database access"),
    )
    with pytest.raises(ValueError, match="256 KiB"):
        ml_api._finish_stock_pool_training_task(
            task_id=1,
            status="succeeded",
            result={
                "model_version": "v1", "stock_pool_id": "a" * 16,
                "artifact_sha256": "b" * 64, "sample_counts": {"train": 10},
                "validation_metrics": {"detail": "x" * (256 * 1024)},
            },
        )


def test_training_task_stale_flag_rejects_mixed_aware_and_naive_heartbeat_timestamps():
    naive_now = datetime(2026, 12, 22, 10, 0)
    aware_heartbeat = datetime(2026, 12, 22, 9, 59, tzinfo=timezone.utc)
    assert ml_api._stock_pool_training_task_is_stale(
        status="running", heartbeat_at=aware_heartbeat, now=naive_now,
    ) is True

    aware_now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    naive_heartbeat = datetime(2026, 12, 22, 9, 59)
    assert ml_api._stock_pool_training_task_is_stale(
        status="running", heartbeat_at=naive_heartbeat, now=aware_now,
    ) is True


@pytest.mark.parametrize("model_version", ["v1\nadmin", "v1\u0085admin", "v" * 161])
def test_training_task_success_rejects_unsafe_model_version_before_database(
    model_version, monkeypatch,
):
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: pytest.fail("invalid model version must be rejected before database access"),
    )
    with pytest.raises(ValueError, match="模型身份"):
        ml_api._finish_stock_pool_training_task(
            task_id=1,
            status="succeeded",
            result={
                "model_version": model_version,
                "stock_pool_id": "a" * 16,
                "artifact_sha256": "b" * 64,
                "sample_counts": {"train": 10},
            },
        )

@pytest.mark.parametrize(
    "snapshot",
    [
        '{"codes":["sh600000"],"codes":["sz000001"]}',
        '{"metrics":{"score":NaN}}',
        '{"metrics":{"score":Infinity}}',
        '{"outer":{"value":1,"value":2}}',
    ],
)
def test_training_task_snapshot_rejects_duplicate_keys_and_non_finite_numbers(snapshot):
    with pytest.raises(ValueError):
        ml_api._load_stock_pool_task_snapshot(snapshot)


def test_training_task_snapshot_accepts_strict_nested_json_object():
    snapshot = ml_api._load_stock_pool_task_snapshot(
        '{"codes":["sh600000"],"metrics":{"score":0.75}}'
    )
    assert snapshot == {"codes": ["sh600000"], "metrics": {"score": 0.75}}



def test_training_task_snapshot_rejects_excessively_nested_json():
    snapshot = '{"nested":' + ("[" * 2000) + "0" + ("]" * 2000) + "}"
    with pytest.raises(ValueError, match="嵌套层级"):
        ml_api._load_stock_pool_task_snapshot(snapshot)


@pytest.mark.parametrize(
    ("request_json", "result_json", "expected_request", "expected_result"),
    [
        ('{"codes":["sh600000"],"codes":["sz000001"]}', None, "invalid", "valid"),
        ('{"codes":["sh600000"]}', '{"model_version":"v1","model_version":"v2"}', "valid", "invalid"),
        ('{"codes":["sh600000"]}', '{"metric":NaN}', "valid", "invalid"),
    ],
)
def test_training_task_list_rejects_ambiguous_or_non_finite_snapshots(
    monkeypatch, request_json, result_json, expected_request, expected_result,
):
    calls = []
    rows = [{
        "id": 37, "status": "failed", "source": "baostock",
        "adjust_type": "qfq", "start_date": date(2025, 1, 1),
        "end_date": date(2025, 12, 31), "horizon": 5,
        "stock_pool_id": "e" * 16, "request_json": request_json,
        "result_json": result_json, "error_code": "TRAINING_FAILED",
        "created_at": datetime(2026, 12, 22, 9),
        "started_at": datetime(2026, 12, 22, 9),
        "finished_at": datetime(2026, 12, 22, 9, 1),
        "heartbeat_at": datetime(2026, 12, 22, 9, 1),
        "cancel_requested": False,
        "attempt_count": 1, "max_attempts": 3, "next_retry_at": None,
    }]
    monkeypatch.setattr(ml_api, "SessionLocal", lambda: _Session(calls, rows=rows))
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-a"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-a"}
    try:
        response = TestClient(web.app).get("/api/v1/models/stock-pool/training-tasks?limit=5")
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["request_integrity"] == expected_request
    assert item["result_integrity"] == expected_result
    if expected_result == "invalid":
        assert item["result"] is None
