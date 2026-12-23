from fastapi.testclient import TestClient

import ashare.web as web
from ashare.ml import api as ml_api


class _Result:
    def __init__(self, value):
        self.value = value

    def mappings(self):
        return self

    def one_or_none(self):
        return self.value

    def all(self):
        return self.value


class _Session:
    def __init__(self, calls, lifecycle, versions, audit, rollout_accounts):
        self.calls = calls
        self.lifecycle = lifecycle
        self.versions = versions
        self.audit = audit
        self.rollout_accounts = rollout_accounts

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, params):
        sql = str(statement)
        self.calls.append((sql, params))
        if "FROM ml_stock_pool_model_lifecycle" in sql:
            return _Result(self.lifecycle)
        if "FROM ml_stock_pool_model_versions" in sql:
            return _Result(self.versions)
        if "FROM ml_stock_pool_model_audit" in sql:
            return _Result(self.audit)
        if "FROM ml_stock_pool_rollout_accounts" in sql:
            return _Result(self.rollout_accounts)
        raise AssertionError("unexpected lifecycle query")


def test_lifecycle_status_is_owner_scoped_and_returns_versions_and_audit(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", "test-api-key-for-lifecycle-status")
    calls = []
    lifecycle = {
        "champion_version_id": 11,
        "previous_version_id": 9,
        "candidate_version_id": 12,
        "rollout_state": "shadow",
        "rollout_started_at": "2026-12-01T09:00:00",
        "version": 4,
        "updated_at": "2026-12-20T09:00:00",
    }
    versions = [{
        "id": 12,
        "model_version": "model-v12",
        "state": "candidate",
        "closed_trades": 36,
        "evaluation_json": '{"sharpe_ratio": 0.9}',
        "created_at": "2026-12-01T08:00:00",
    }]
    audit = [{
        "action": "shadow_started",
        "from_version_id": 11,
        "to_version_id": 12,
        "reason": "walk-forward OOS passed",
        "snapshot_json": '{"pipeline_fingerprint": "abc"}',
        "created_at": "2026-12-01T09:00:00",
    }]
    rollout_accounts = [{
        "candidate_version_id": 12,
        "account_id": "paper-account-12",
        "market_source": "baostock",
        "adjust_type": "qfq",
        "created_at": "2026-12-01T09:00:00",
    }]
    monkeypatch.setattr(
        ml_api,
        "SessionLocal",
        lambda: _Session(calls, lifecycle, versions, audit, rollout_accounts),
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-1"}
    try:
        response = TestClient(web.app).get(
            "/api/v1/models/stock-pool/lifecycle",
            params={"pool_id": "a" * 16, "horizon": 5, "limit": 10},
            headers={"X-API-Key": "test-api-key-for-lifecycle-status"},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    payload = response.json()
    assert payload["lifecycle"]["rollout_state"] == "shadow"
    assert payload["lifecycle"]["champion_version_id"] == 11
    assert payload["versions"][0]["evaluation"]["sharpe_ratio"] == 0.9
    assert payload["audit"][0]["snapshot"]["pipeline_fingerprint"] == "abc"
    assert payload["rollout_accounts"][0]["account_id"] == "paper-account-12"
    assert all(call[1]["owner"] == "owner-1" for call in calls)
    assert all("artifact_path" not in row for row in payload["versions"])


def test_lifecycle_status_requires_a_signed_in_user_even_with_shared_api_key(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", "test-api-key-for-lifecycle-status")
    response = TestClient(web.app).get(
        "/api/v1/models/stock-pool/lifecycle",
        params={"pool_id": "a" * 16},
        headers={"X-API-Key": "test-api-key-for-lifecycle-status"},
    )
    assert response.status_code == 401


def test_lifecycle_status_rejects_invalid_pool_id_before_database_access(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", "test-api-key-for-lifecycle-status")
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-1"}
    monkeypatch.setattr(
        ml_api,
        "SessionLocal",
        lambda: (_ for _ in ()).throw(AssertionError("database must not be accessed")),
    )
    try:
        response = TestClient(web.app).get(
            "/api/v1/models/stock-pool/lifecycle",
            params={"pool_id": "not-a-valid-pool"},
            headers={"X-API-Key": "test-api-key-for-lifecycle-status"},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)
    assert response.status_code == 422


def test_rollout_account_binding_requires_signed_in_owner_even_with_api_key(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", "test-api-key-for-lifecycle-status")
    called = []
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_monitor.bind_rollout_account",
        lambda **kwargs: called.append(kwargs),
    )
    response = TestClient(web.app).post(
        "/api/v1/models/stock-pool/rollout-account",
        json={"pool_id": "a" * 16, "horizon": 5, "account_id": "paper-account"},
        headers={"X-API-Key": "test-api-key-for-lifecycle-status"},
    )
    assert response.status_code == 401
    assert called == []


def test_rollout_account_binding_uses_authenticated_owner(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", "test-api-key-for-lifecycle-status")
    called = []
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_monitor.bind_rollout_account",
        lambda **kwargs: called.append(kwargs),
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-42"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-42"}
    try:
        response = TestClient(web.app).post(
            "/api/v1/models/stock-pool/rollout-account",
            json={"pool_id": "b" * 16, "horizon": 10, "account_id": "paper-account-42"},
            headers={"X-API-Key": "test-api-key-for-lifecycle-status"},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)
    assert response.status_code == 200
    assert called == [{
        "owner_id": "owner-42", "pool_id": "b" * 16,
        "horizon_days": 10, "account_id": "paper-account-42",
    }]


def test_shared_api_key_cannot_train_predict_shadow_or_optimize_private_stock_pool(
    monkeypatch,
):
    monkeypatch.setenv("STOCK1_API_KEY", "test-api-key-for-lifecycle-status")
    monkeypatch.setattr(
        ml_api, "SessionLocal",
        lambda: (_ for _ in ()).throw(AssertionError("API-key-only request must not query private model data")),
    )
    client = TestClient(web.app)
    headers = {"X-API-Key": "test-api-key-for-lifecycle-status"}
    optimize_payload = {
        "pool_id": "c" * 16,
        "horizon": 5,
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
    }
    train = client.post(
        "/api/v1/models/stock-pool/train",
        json={
            "codes": ["sh600000"],
            "start_date": "2024-01-01",
            "end_date": "2024-12-31",
        },
        headers=headers,
    )
    prediction = client.get(
        "/api/v1/predictions/stock-pool",
        params={"pool_id": "c" * 16, "horizon": 5},
        headers=headers,
    )
    shadow_prediction = client.get(
        "/api/v1/models/stock-pool/shadow-predictions",
        params={"pool_id": "c" * 16, "horizon": 5},
        headers=headers,
    )
    optimization = client.post(
        "/api/v1/models/stock-pool/optimize",
        json=optimize_payload,
        headers=headers,
    )

    assert [
        train.status_code, prediction.status_code,
        shadow_prediction.status_code, optimization.status_code,
    ] == [401, 401, 401, 401]

def test_paired_comparison_metrics_are_owner_scoped_and_return_attribution(monkeypatch):
    from datetime import date
    calls = []

    class OwnedResult:
        def scalar_one_or_none(self):
            return 31

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def execute(self, statement, params):
            calls.append((str(statement), params))
            return OwnedResult()

    expected = {
        "comparison_run_id": 31,
        "status": "running",
        "through_trade_date": "2026-12-18",
        "candidate_metrics": {"net_return": 0.08, "max_drawdown": 0.04},
        "incumbent_metrics": {"net_return": 0.05, "max_drawdown": 0.03},
        "relative_gate": {"passed": True, "observation_days": 20},
    }
    monkeypatch.setattr(ml_api, "SessionLocal", lambda: Session())
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_comparison.load_paired_comparison_metrics",
        lambda session, **kwargs: expected,
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-31"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-31"}
    try:
        response = TestClient(web.app).get(
            "/api/v1/models/stock-pool/paired-comparisons/31/metrics",
            params={"through_trade_date": "2026-12-18"},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    assert response.json() == expected
    assert calls[0][1] == {"run": 31, "owner": "owner-31"}
    assert "owner_id=:owner" in calls[0][0]


def test_paired_comparison_metrics_hide_other_users_runs(monkeypatch):
    calls = []

    class MissingResult:
        def scalar_one_or_none(self):
            return None

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def execute(self, statement, params):
            calls.append((str(statement), params))
            return MissingResult()

    monkeypatch.setattr(ml_api, "SessionLocal", lambda: Session())
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_comparison.load_paired_comparison_metrics",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not load foreign run")),
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-a"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-a"}
    try:
        response = TestClient(web.app).get(
            "/api/v1/models/stock-pool/paired-comparisons/31/metrics",
            params={"through_trade_date": "2026-12-18"},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 404
    assert calls[0][1] == {"run": 31, "owner": "owner-a"}


def test_paired_comparison_metrics_requires_valid_date_and_positive_run_id():
    client = TestClient(web.app)
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-a", "role": "user"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-a", "role": "user"}
    try:
        missing_date = client.get("/api/v1/models/stock-pool/paired-comparisons/0/metrics")
        malformed_date = client.get(
            "/api/v1/models/stock-pool/paired-comparisons/31/metrics",
            params={"through_trade_date": "not-a-date"},
        )
        assert missing_date.status_code == 422
        assert malformed_date.status_code == 422
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

def test_list_paired_comparison_runs_is_scoped_to_signed_in_owner(monkeypatch):
    from datetime import date

    rows = [{
        "id": 31,
        "candidate_version_id": 12,
        "incumbent_version_id": 11,
        "common_start_date": date(2026, 12, 1),
        "status": "running",
        "created_at": "2026-12-01T09:00:00",
        "updated_at": "2026-12-22T09:00:00",
    }]
    calls = []

    class Result:
        def mappings(self):
            return self
        def all(self):
            return rows

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def execute(self, statement, params):
            calls.append((str(statement), params))
            return Result()

    monkeypatch.setattr(ml_api, "SessionLocal", lambda: Session())
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-list"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-list"}
    try:
        response = TestClient(web.app).get(
            "/api/v1/models/stock-pool/paired-comparisons",
            params={"pool_id": "a" * 16, "horizon": 5, "limit": 10},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == 31
    assert calls[0][1] == {
        "owner": "owner-list", "pool": "a" * 16,
        "horizon": 5, "limit": 10,
    }
    assert "owner_id=:owner" in calls[0][0]

def test_paired_comparison_metrics_returns_conflict_when_evidence_is_incomplete(monkeypatch):
    from ashare.ml.model_lifecycle import ModelLifecycleError

    class OwnedResult:
        def scalar_one_or_none(self):
            return 31

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def execute(self, _statement, _params):
            return OwnedResult()

    monkeypatch.setattr(ml_api, "SessionLocal", lambda: Session())

    def incomplete_evidence(*_args, **_kwargs):
        raise ModelLifecycleError("paired comparison 存在缺失交易日")

    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_comparison.load_paired_comparison_metrics",
        incomplete_evidence,
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-31"}
    web.app.dependency_overrides[web._current_user] = lambda: {"id": "owner-31"}
    try:
        response = TestClient(web.app).get(
            "/api/v1/models/stock-pool/paired-comparisons/31/metrics",
            params={"through_trade_date": "2026-12-18"},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 409
    assert "缺失交易日" in response.json()["detail"]

