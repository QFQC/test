from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import ashare.web as web


API_KEY = "x" * 40


@pytest.mark.parametrize("status", ["running", "failed"])
def test_incomplete_backtest_artifacts_are_not_listed_or_downloadable(
    monkeypatch, tmp_path: Path, status: str
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    report_dir = tmp_path / "reports" / "run-123"
    report_dir.mkdir(parents=True)
    (report_dir / "summary.json").write_text('{"partial": true}', encoding="utf-8")

    class FakeRegistry:
        def __new__(cls, *args, **kwargs):
            return super().__new__(cls)

        def get_run(self, run_id):
            assert run_id == "run-123"
            return {
                "run_id": run_id,
                "status": status,
                "config": {},
                "result": {},
                "checkpoint_path": None,
                "output_dir": str(report_dir),
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
    )
    client = TestClient(web.app)
    headers = {"X-API-Key": API_KEY}

    detail = client.get("/api/v1/backtests/runs/run-123", headers=headers)
    assert detail.status_code == 404

    download = client.get(
        "/api/v1/backtests/runs/run-123/artifacts/summary.json",
        headers=headers,
    )
    assert download.status_code == 404


def test_backtest_entrypoints_cannot_bypass_stock_pool_owner_check_with_whitespace(monkeypatch):
    from datetime import date
    from fastapi import HTTPException
    import ashare.web as web

    calls = []

    def deny(pool_id, horizon, user):
        calls.append((pool_id, horizon, user["id"]))
        raise HTTPException(status_code=403, detail="owner check invoked")

    monkeypatch.setattr(web, "_assert_stock_pool_model_access", deny)
    base = {
        "start_date": date(2024, 1, 1),
        "end_date": date(2024, 12, 31),
        "strategy_name": " ml_stock_pool ",
        "strategy_params": {"pool_id": "a" * 16, "horizon": 5},
        "codes": ["sh600000"],
    }
    user = {"id": "owner-1"}

    with pytest.raises(HTTPException) as single:
        web.execute_backtest_api(
            web.BacktestExecutionRequest(**base), user=user, _compute_slot=None,
        )
    assert single.value.status_code == 403

    multi_payload = web.MultiStrategyExecutionRequest(
        backtest=web.BacktestExecutionRequest(**{**base, "strategy_name": "other"}),
        strategies=[
            web.StrategySpecRequest(
                name=" ml_stock_pool ",
                params={"pool_id": "a" * 16, "horizon": 5},
            ),
            web.StrategySpecRequest(name="momentum"),
        ],
    )
    with pytest.raises(HTTPException) as multi:
        web.execute_multi_strategy_backtest_api(
            multi_payload, user=user, _compute_slot=None,
        )
    assert multi.value.status_code == 403

    optimization_payload = web.BacktestOptimizationRequest(
        backtest=web.BacktestExecutionRequest(**base),
        experiment_id="owner-check",
        parameter_space={"min_probability": [0.5, 0.6]},
    )
    with pytest.raises(HTTPException) as optimization:
        web.execute_backtest_optimization_api(
            optimization_payload, user=user, _compute_slot=None,
        )
    assert optimization.value.status_code == 403
    assert calls == [
        ("a" * 16, 5, "owner-1"),
        ("a" * 16, 5, "owner-1"),
        ("a" * 16, 5, "owner-1"),
    ]


@pytest.mark.parametrize("identity_key", ["pool_id", " horizon ", "pool_id ", " owner_id "])
def test_ml_stock_pool_backtest_optimization_rejects_model_identity_override(identity_key):
    from datetime import date
    from fastapi import HTTPException
    import ashare.web as web

    payload = web.BacktestOptimizationRequest(
        backtest=web.BacktestExecutionRequest(
            start_date=date(2024, 1, 1),
            end_date=date(2024, 12, 31),
            strategy_name="ml_stock_pool",
            strategy_params={"pool_id": "a" * 16, "horizon": 5},
            codes=["sh600000"],
        ),
        experiment_id="identity-override",
        parameter_space={
            identity_key: (
                ["b" * 16] if identity_key.strip() == "pool_id"
                else ["attacker"] if identity_key.strip() == "owner_id"
                else [10]
            ),
        },
    )
    with pytest.raises(HTTPException) as exc:
        web.execute_backtest_optimization_api(
            payload, user={"id": "owner-1"}, _compute_slot=None,
        )
    assert exc.value.status_code == 422


def test_multi_strategy_run_record_keeps_first_ml_strategy_model_identity(monkeypatch):
    from datetime import date
    import ashare.web as web

    payload = web.MultiStrategyExecutionRequest(
        backtest=web.BacktestExecutionRequest(
            start_date=date(2024, 1, 1),
            end_date=date(2024, 12, 31),
            strategy_name="placeholder",
            codes=["sh600000"],
        ),
        strategies=[
            web.StrategySpecRequest(
                name="ml_stock_pool",
                params={"pool_id": "a" * 16, "horizon": 10},
            ),
            web.StrategySpecRequest(name="momentum"),
        ],
    )
    config, multi = payload.to_configs()
    assert config.strategy_name == "ml_stock_pool"
    assert config.strategy_params == {"pool_id": "a" * 16, "horizon": 10}

    checks = []
    monkeypatch.setattr(
        web, "_assert_stock_pool_model_access",
        lambda pool_id, horizon, user: checks.append((pool_id, horizon, user["id"])),
    )
    record = {
        "config": {
            "backtest": {
                "strategy_name": config.strategy_name,
                "strategy_params": config.strategy_params,
            },
            "multi_strategy": {
                "strategies": [
                    {"name": item.name, "params": dict(item.params)}
                    for item in multi.strategies
                ],
            },
        },
    }
    web._assert_stock_pool_models_in_run_record(record, {"id": "owner-1"})
    assert checks == [
        ("a" * 16, 10, "owner-1"),
        ("a" * 16, 10, "owner-1"),
    ]


def test_completed_backtest_artifacts_remain_downloadable(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    report_dir = tmp_path / "reports" / "run-123"
    report_dir.mkdir(parents=True)
    (report_dir / "summary.json").write_text('{"complete": true}', encoding="utf-8")

    class FakeRegistry:
        def __new__(cls, *args, **kwargs):
            return super().__new__(cls)

        def get_run(self, run_id):
            return {
                "run_id": run_id,
                "metadata": {"owner_id": "owner-1"},
                "status": "completed",
                "config": {"strategy_name": "momentum", "strategy_params": {}},
                "output_dir": str(report_dir),
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
    )
    client = TestClient(web.app)
    original_overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    try:
        response = client.get(
            "/api/v1/backtests/runs/run-123/artifacts/summary.json",
        )
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original_overrides)
    assert response.status_code == 200
    assert response.json() == {"complete": True}


def test_persisted_run_ownership_checks_normalize_strategy_names(monkeypatch):
    checks = []
    monkeypatch.setattr(
        web, "_assert_stock_pool_model_access",
        lambda pool_id, horizon, user: checks.append(
            (pool_id, horizon, user["id"])
        ),
    )
    web._assert_stock_pool_models_in_run_record({
        "config": {
            "strategy_name": " ml_stock_pool ",
            "strategy_params": {"pool_id": "a" * 16, "horizon": 5},
            "multi_strategy": {
                "strategies": [{
                    "name": " ml_stock_pool ",
                    "params": {"pool_id": "b" * 16, "horizon": 10},
                }],
            },
        },
    }, {"id": "requesting-user"})
    assert checks == [
        ("a" * 16, 5, "requesting-user"),
        ("b" * 16, 10, "requesting-user"),
    ]


def test_optimization_batch_ownership_normalizes_strategy_identity(monkeypatch):
    checks = []
    monkeypatch.setattr(
        web, "_assert_stock_pool_model_access",
        lambda pool_id, horizon, user: checks.append(
            (pool_id, horizon, user["id"])
        ),
    )

    class Registry:
        def get_run(self, run_id):
            raise AssertionError("identity check should happen before trial lookup")

    web._assert_stock_pool_optimization_batch_access({
        "batch": {
            "strategy_identity": {
                "strategy_name": " ml_stock_pool ",
                "pool_id": "c" * 16,
                "horizon": 15,
            },
            "trial_records": [],
        },
    }, Registry(), {"id": "requesting-user"})

    assert checks == [("c" * 16, 15, "requesting-user")]



@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/v1/backtests/runs/run-private",
        "/api/v1/backtests/runs/run-private/artifacts/summary.json",
    ],
)
def test_backtest_run_routes_deny_cross_account_stock_pool_artifacts(
    monkeypatch, tmp_path: Path, endpoint: str
):
    import json

    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    report_dir = tmp_path / "reports" / "run-private"
    report_dir.mkdir(parents=True)
    (report_dir / "summary.json").write_text('{"private": true}', encoding="utf-8")
    model_path = tmp_path / "private-model.json"
    model_path.write_text(json.dumps({
        "stock_pool_id": "a" * 16,
        "owner_id": "real-owner",
        "universe_scope": "user_selected_stock_pool",
    }), encoding="utf-8")
    monkeypatch.setattr(
        "ashare.ml.api._stock_pool_model_path",
        lambda pool_id, horizon: model_path,
    )

    class FakeRegistry:
        def __new__(cls, *args, **kwargs):
            return super().__new__(cls)

        def get_run(self, run_id):
            return {
                "run_id": run_id,
                "status": "completed",
                "config": {
                    "strategy_name": "ml_stock_pool",
                    "strategy_params": {"pool_id": "a" * 16, "horizon": 5},
                },
                "output_dir": str(report_dir),
            }

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    client = TestClient(web.app)
    original_overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "other-account"}
    try:
        response = client.get(endpoint)
        assert response.status_code == 404
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original_overrides)


def test_optimization_batch_route_denies_cross_account_stock_pool_model(
    monkeypatch, tmp_path: Path
):
    import json

    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    model_path = tmp_path / "private-model.json"
    model_path.write_text(json.dumps({
        "stock_pool_id": "b" * 16,
        "owner_id": "real-owner",
        "universe_scope": "user_selected_stock_pool",
    }), encoding="utf-8")
    monkeypatch.setattr(
        "ashare.ml.api._stock_pool_model_path",
        lambda pool_id, horizon: model_path,
    )

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass

        def get_optimization_batch(self, batch_id):
            return {
                "batch": {
                    "strategy_identity": {
                        "strategy_name": "ml_stock_pool",
                        "pool_id": "b" * 16,
                        "horizon": 10,
                    },
                    "trial_records": [],
                },
                "result": {},
            }

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    client = TestClient(web.app)
    original_overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "other-account"}
    try:
        response = client.get("/api/v1/backtests/optimization-batches/private-batch")
        assert response.status_code == 404
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original_overrides)


def test_shared_api_key_without_user_identity_cannot_load_private_stock_pool_model():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        web._assert_stock_pool_model_access("a" * 16, 5, None)
    assert exc.value.status_code == 401

@pytest.mark.parametrize(
    "record",
    [
        {},
        {"config": None},
        {"config": {}},
        {"config": {"backtest": None}},
        {"config": {"strategy_name": "momentum", "multi_strategy": {"strategies": []}}},
        {"config": {"strategy_name": "momentum", "multi_strategy": {"strategies": [None]}}},
    ],
)
def test_persisted_run_ownership_rejects_missing_or_corrupt_identity(record):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        web._assert_stock_pool_models_in_run_record(record, {"id": "requesting-user"})
    assert exc.value.status_code == 404


def _write_private_pool_model(monkeypatch, tmp_path: Path, pool_id: str, horizon: int):
    import json

    model_path = tmp_path / f"private-model-{horizon}.json"
    model_path.write_text(json.dumps({
        "stock_pool_id": pool_id,
        "owner_id": "real-owner",
        "universe_scope": "user_selected_stock_pool",
    }), encoding="utf-8")
    monkeypatch.setattr(
        "ashare.ml.api._stock_pool_model_path",
        lambda requested_pool, requested_horizon: model_path,
    )


def test_resume_backtest_route_denies_other_accounts_private_stock_pool_model(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    _write_private_pool_model(monkeypatch, tmp_path, "c" * 16, 5)

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass

        def get_run(self, run_id):
            return {
                "run_id": run_id,
                "status": "failed",
                "config": {
                    "strategy_name": "ml_stock_pool",
                    "strategy_params": {"pool_id": "c" * 16, "horizon": 5},
                },
                "checkpoint_path": None,
            }

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    client = TestClient(web.app)
    original_overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "other-account"}
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    try:
        response = client.post("/api/v1/backtests/runs/private-run/resume")
        assert response.status_code == 404
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original_overrides)


def test_backtest_run_listing_hides_other_accounts_private_stock_pool_runs(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    _write_private_pool_model(monkeypatch, tmp_path, "d" * 16, 10)

    class FakeRegistry:
        def list_runs(self, status=None):
            return [{
                "run_id": "private-run",
                "status": "completed",
                "config": {
                    "strategy_name": "ml_stock_pool",
                    "strategy_params": {"pool_id": "d" * 16, "horizon": 10},
                },
                "result": {"total_return": 0.5},
            }]

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    response = TestClient(web.app).get(
        "/api/v1/backtests/runs",
        headers={"X-API-Key": API_KEY},
    )
    assert response.status_code == 200
    assert response.json()["items"] == []


def test_optimization_batch_listing_hides_other_accounts_private_models(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "optimization_batches").mkdir()
    _write_private_pool_model(monkeypatch, tmp_path, "e" * 16, 15)

    class FakeRegistry:
        def list_optimization_batches(self, experiment_id=None):
            return [{
                "batch_id": "private-batch",
                "strategy_identity": {
                    "strategy_name": "ml_stock_pool",
                    "pool_id": "e" * 16,
                    "horizon": 15,
                },
                "trial_records": [],
                "registration_status": "completed",
            }]

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    response = TestClient(web.app).get(
        "/api/v1/backtests/optimization-batches",
        headers={"X-API-Key": API_KEY},
    )
    assert response.status_code == 200
    assert response.json()["items"] == []


def test_experiment_listing_hides_experiments_with_only_private_stock_pool_runs(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "experiments").mkdir()
    (tmp_path / "runs").mkdir()
    _write_private_pool_model(monkeypatch, tmp_path, "f" * 16, 20)

    class FakeRegistry:
        def list_experiments(self):
            return [{
                "experiment_id": "private-experiment",
                "description": "private stock-pool model experiment",
                "run_ids": ["private-run"],
            }]

        def get_run(self, run_id):
            assert run_id == "private-run"
            return {
                "run_id": run_id,
                "status": "completed",
                "config": {
                    "strategy_name": "ml_stock_pool",
                    "strategy_params": {"pool_id": "f" * 16, "horizon": 20},
                },
            }

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    response = TestClient(web.app).get(
        "/api/v1/backtests/experiments",
        headers={"X-API-Key": API_KEY},
    )

    assert response.status_code == 200
    assert response.json()["items"] == []


def test_optimization_registration_resume_route_denies_cross_account_model_before_registration(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    _write_private_pool_model(monkeypatch, tmp_path, "9" * 16, 5)
    registration_calls = []

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass

        def get_optimization_batch(self, batch_id):
            return {
                "batch": {
                    "strategy_identity": {
                        "strategy_name": "ml_stock_pool",
                        "pool_id": "9" * 16,
                        "horizon": 5,
                    },
                    "trial_records": [],
                    "registration_status": "registering",
                },
                "result": {"trials": []},
            }

        def register_optimization_result(self, **kwargs):
            registration_calls.append(kwargs)
            return {"registration_status": "completed"}

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    client = TestClient(web.app)
    original_overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "other-account"}
    try:
        response = client.post(
            "/api/v1/backtests/optimization-batches/private-batch/resume-registration",
            json={
                "backtest": {
                    "start_date": "2024-01-01",
                    "end_date": "2024-12-31",
                    "strategy_name": "ml_stock_pool",
                    "strategy_params": {"pool_id": "9" * 16, "horizon": 5},
                    "codes": ["sh600000"],
                },
                "experiment_id": "private-experiment",
            },
        )
        assert response.status_code == 404
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original_overrides)

    assert registration_calls == []



def test_optimization_registration_resume_normalizes_model_identity_and_injects_authenticated_owner(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    owner_checks = []
    registration_calls = []

    monkeypatch.setattr(
        web, "_assert_stock_pool_model_access",
        lambda pool_id, horizon, user: owner_checks.append(
            (pool_id, horizon, user["id"])
        ),
    )

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass

        def get_optimization_batch(self, batch_id):
            return {
                "batch": {
                    "strategy_identity": {
                        "strategy_name": "ml_stock_pool",
                        "pool_id": "a" * 16,
                        "horizon": 5,
                    },
                    "trial_records": [],
                    "registration_status": "registering",
                },
                "result": {"method": "grid_search", "trials": []},
            }

        def register_optimization_result(self, **kwargs):
            registration_calls.append(kwargs)
            return {"registration_status": "completed"}

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    client = TestClient(web.app)
    original_overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = (
        lambda: {"id": "authenticated-owner"}
    )
    try:
        response = client.post(
            "/api/v1/backtests/optimization-batches/private-batch/resume-registration",
            json={
                "backtest": {
                    "start_date": "2024-01-01",
                    "end_date": "2024-12-31",
                    "strategy_name": " ml_stock_pool ",
                    "strategy_params": {
                        "pool_id": "a" * 16,
                        "horizon": 5,
                        "owner_id": "attacker-supplied-owner",
                    },
                    "codes": ["sh600000"],
                },
                "experiment_id": "private-experiment",
            },
        )
        assert response.status_code == 200
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original_overrides)

    assert owner_checks == [
        ("a" * 16, 5, "authenticated-owner"),
        ("a" * 16, 5, "authenticated-owner"),
    ]
    assert len(registration_calls) == 1
    assert registration_calls[0]["base_config"].strategy_params["owner_id"] == "authenticated-owner"


def test_optimization_registration_resume_rejects_batch_identity_mismatch_before_registration(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    registration_calls = []

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass

        def get_optimization_batch(self, batch_id):
            return {
                "batch": {
                    "strategy_identity": {
                        "strategy_name": "ml_stock_pool",
                        "pool_id": "b" * 16,
                        "horizon": 5,
                    },
                    "trial_records": [],
                    "registration_status": "registering",
                },
                "result": {"method": "grid_search", "trials": []},
            }

        def register_optimization_result(self, **kwargs):
            registration_calls.append(kwargs)
            return {"registration_status": "completed"}

    monkeypatch.setattr("ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry)
    monkeypatch.setattr(web, "_assert_stock_pool_model_access", lambda *args: None)
    client = TestClient(web.app)
    original_overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner"}
    try:
        response = client.post(
            "/api/v1/backtests/optimization-batches/private-batch/resume-registration",
            json={
                "backtest": {
                    "start_date": "2024-01-01",
                    "end_date": "2024-12-31",
                    "strategy_name": "ml_stock_pool",
                    "strategy_params": {"pool_id": "c" * 16, "horizon": 5},
                    "codes": ["sh600000"],
                },
                "experiment_id": "private-experiment",
            },
        )
        assert response.status_code == 404
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original_overrides)

    assert registration_calls == []


def test_backtest_execution_entrypoints_deny_real_cross_account_model_before_work(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    _write_private_pool_model(monkeypatch, tmp_path, "8" * 16, 5)
    service_calls = []

    monkeypatch.setattr(
        "ashare.backtest.service.run_backtest_service",
        lambda **kwargs: service_calls.append(("single", kwargs)),
    )
    monkeypatch.setattr(
        "ashare.backtest.service.run_multi_strategy_backtest_service",
        lambda **kwargs: service_calls.append(("multi", kwargs)),
    )
    monkeypatch.setattr(
        "ashare.backtest.optimization_service.run_registered_optimization",
        lambda *args, **kwargs: service_calls.append(("optimization", kwargs)),
    )

    client = TestClient(web.app)
    original_overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "other-account"}
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    base = {
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
        "strategy_name": "ml_stock_pool",
        "strategy_params": {"pool_id": "8" * 16, "horizon": 5},
        "codes": ["sh600000"],
    }
    try:
        single = client.post("/api/v1/backtests/runs", json=base)
        multi = client.post(
            "/api/v1/backtests/multi-strategy-runs",
            json={
                "backtest": {**base, "strategy_name": "momentum", "strategy_params": {}},
                "strategies": [
                    {
                        "name": "ml_stock_pool",
                        "params": {"pool_id": "8" * 16, "horizon": 5},
                    },
                    {"name": "momentum", "params": {}},
                ],
            },
        )
        optimization = client.post(
            "/api/v1/backtests/optimization-batches",
            json={
                "backtest": base,
                "experiment_id": "private-model-run",
                "parameter_space": {"min_probability": [0.5, 0.6]},
            },
        )
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original_overrides)

    assert [single.status_code, multi.status_code, optimization.status_code] == [404, 404, 404]
    assert service_calls == []


def test_single_backtest_overrides_caller_supplied_owner_id_with_authenticated_user(
    monkeypatch, tmp_path: Path
):
    from datetime import date
    from types import SimpleNamespace

    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    monkeypatch.setattr(web, "_assert_stock_pool_model_access", lambda *args: None)
    monkeypatch.setattr(
        web, "_allocate_backtest_artifacts",
        lambda *_args: ("run-owner", tmp_path / "checkpoint", tmp_path / "output"),
    )
    monkeypatch.setattr(web, "_available_backtest_artifacts", lambda *_args: [])
    captured = {}

    def run_backtest_service(**kwargs):
        captured["owner_id"] = kwargs["config"].strategy_params["owner_id"]
        return SimpleNamespace(
            metadata={"run_id": "run-owner"}, strategy_name="ml_stock_pool",
            start_date=date(2024, 1, 1), end_date=date(2024, 12, 31),
            initial_cash=1_000_000, final_equity=1_010_000,
            total_return=0.01, annualized_return=0.01, max_drawdown=0.02,
            sharpe_ratio=1.0, win_rate=0.5, trades=[], warnings=[],
        )

    monkeypatch.setattr("ashare.backtest.service.run_backtest_service", run_backtest_service)
    client = TestClient(web.app)
    overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "authenticated-user"}
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    try:
        response = client.post("/api/v1/backtests/runs", json={
            "start_date": "2024-01-01", "end_date": "2024-12-31",
            "strategy_name": "ml_stock_pool",
            "strategy_params": {"pool_id": "a" * 16, "horizon": 5, "owner_id": "attacker"},
            "codes": ["sh600000"],
        })
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(overrides)

    assert response.status_code == 200
    assert captured == {"owner_id": "authenticated-user"}


def test_multi_strategy_backtest_overrides_each_ml_owner_id_with_authenticated_user(
    monkeypatch, tmp_path: Path
):
    from datetime import date
    from types import SimpleNamespace

    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    monkeypatch.setattr(web, "_assert_stock_pool_model_access", lambda *args: None)
    monkeypatch.setattr(
        web, "_allocate_backtest_artifacts",
        lambda *_args: ("multi-owner", tmp_path / "checkpoint", tmp_path / "output"),
    )
    monkeypatch.setattr(web, "_available_backtest_artifacts", lambda *_args: [])
    captured = {}

    def run_multi_strategy_backtest_service(**kwargs):
        captured["base_owner"] = kwargs["config"].strategy_params["owner_id"]
        captured["owners"] = [
            spec.params.get("owner_id")
            for spec in kwargs["multi_strategy_config"].strategies
            if spec.name.strip() == "ml_stock_pool"
        ]
        return SimpleNamespace(
            metadata={"run_id": "multi-owner"}, start_date=date(2024, 1, 1),
            end_date=date(2024, 12, 31), initial_cash=1_000_000,
            final_equity=1_010_000, total_return=0.01,
            annualized_return=0.01, max_drawdown=0.02, sharpe_ratio=1.0,
            win_rate=0.5, trades=[], warnings=[],
        )

    monkeypatch.setattr(
        "ashare.backtest.service.run_multi_strategy_backtest_service",
        run_multi_strategy_backtest_service,
    )
    client = TestClient(web.app)
    overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "authenticated-user"}
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    try:
        response = client.post("/api/v1/backtests/multi-strategy-runs", json={
            "backtest": {
                "start_date": "2024-01-01", "end_date": "2024-12-31",
                "strategy_name": "momentum", "strategy_params": {},
                "codes": ["sh600000"],
            },
            "strategies": [
                {"name": "ml_stock_pool", "params": {
                    "pool_id": "b" * 16, "horizon": 10, "owner_id": "attacker",
                }},
                {"name": "momentum", "params": {}},
            ],
        })
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(overrides)

    assert response.status_code == 200
    assert captured == {
        "base_owner": "authenticated-user",
        "owners": ["authenticated-user"],
    }


def test_ml_stock_pool_optimization_injects_authenticated_owner_id(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    owner_checks = []
    captured = {}
    monkeypatch.setattr(
        web, "_assert_stock_pool_model_access",
        lambda pool_id, horizon, user: owner_checks.append(
            (pool_id, horizon, user["id"])
        ),
    )

    def run_registered_optimization(config, parameter_space, **kwargs):
        captured["owner_id"] = config.strategy_params["owner_id"]
        captured["parameter_space"] = parameter_space
        captured["task_store_dir"] = kwargs["task_store_dir"]
        return {"batch": {"batch_id": "batch-owner"}, "result": {"status": "ok"}}

    monkeypatch.setattr(
        "ashare.backtest.optimization_service.run_registered_optimization",
        run_registered_optimization,
    )
    client = TestClient(web.app)
    overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_user_or_api_key] = lambda: {
        "id": "authenticated-owner",
    }
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    try:
        response = client.post("/api/v1/backtests/optimization-batches", json={
            "backtest": {
                "start_date": "2024-01-01", "end_date": "2024-12-31",
                "strategy_name": "ml_stock_pool",
                "strategy_params": {
                    "pool_id": "e" * 16, "horizon": 5, "owner_id": "attacker",
                },
                "codes": ["sh600000"],
            },
            "experiment_id": "owner-injection",
            "parameter_space": {"top_n": [5, 10]},
        })
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(overrides)

    assert response.status_code == 200
    assert owner_checks == [("e" * 16, 5, "authenticated-owner")]
    assert captured == {
        "owner_id": "authenticated-owner",
        "parameter_space": {"top_n": [5, 10]},
        "task_store_dir": str(tmp_path),
    }


@pytest.mark.parametrize("strategy_name", ["", "   ", "\t\n"])
def test_optimization_batch_rejects_blank_strategy_identity_without_trials(strategy_name):
    from fastapi import HTTPException

    class Registry:
        def get_run(self, run_id):
            raise AssertionError("empty trial list must not query runs")

    with pytest.raises(HTTPException) as exc:
        web._assert_stock_pool_optimization_batch_access({
            "batch": {
                "strategy_identity": {"strategy_name": strategy_name},
                "trial_records": [],
            },
        }, Registry(), {"id": "requesting-user"})
    assert exc.value.status_code == 404


def test_shared_api_key_only_cannot_consume_private_stock_pool_backtests(
    monkeypatch, tmp_path: Path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    service_calls = []
    monkeypatch.setattr(
        "ashare.backtest.service.run_backtest_service",
        lambda **kwargs: service_calls.append(("single", kwargs)),
    )
    monkeypatch.setattr(
        "ashare.backtest.service.run_multi_strategy_backtest_service",
        lambda **kwargs: service_calls.append(("multi", kwargs)),
    )
    monkeypatch.setattr(
        "ashare.backtest.optimization_service.run_registered_optimization",
        lambda *args, **kwargs: service_calls.append(("optimization", kwargs)),
    )
    client = TestClient(web.app)
    overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    base = {
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
        "strategy_name": "ml_stock_pool",
        "strategy_params": {"pool_id": "a" * 16, "horizon": 5},
        "codes": ["sh600000"],
    }
    headers = {"X-API-Key": API_KEY}
    try:
        single = client.post("/api/v1/backtests/runs", json=base, headers=headers)
        multi = client.post(
            "/api/v1/backtests/multi-strategy-runs",
            json={
                "backtest": {**base, "strategy_name": "momentum", "strategy_params": {}},
                "strategies": [
                    {
                        "name": "ml_stock_pool",
                        "params": {"pool_id": "a" * 16, "horizon": 5},
                    },
                    {"name": "momentum", "params": {}},
                ],
            },
            headers=headers,
        )
        optimization = client.post(
            "/api/v1/backtests/optimization-batches",
            json={
                "backtest": base,
                "experiment_id": "api-key-private-model",
                "parameter_space": {"top_n": [5, 10]},
            },
            headers=headers,
        )
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(overrides)

    # Shared API keys authenticate automation, not a private user identity.
    # Reject before looking up private stock-pool artifacts.
    assert [single.status_code, multi.status_code, optimization.status_code] == [
        401, 401, 401,
    ]
    assert service_calls == []


def test_shared_api_key_remains_valid_for_non_private_backtest_automation(
    monkeypatch, tmp_path: Path,
):
    from datetime import date
    from types import SimpleNamespace

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    monkeypatch.setattr(
        web, "_allocate_backtest_artifacts",
        lambda *_args: ("api-key-run", tmp_path / "checkpoint", tmp_path / "output"),
    )
    monkeypatch.setattr(web, "_available_backtest_artifacts", lambda *_args: [])
    captured = {}

    def run_backtest_service(**kwargs):
        captured["strategy_name"] = kwargs["config"].strategy_name
        return SimpleNamespace(
            metadata={"run_id": "api-key-run"}, strategy_name="momentum",
            start_date=date(2024, 1, 1), end_date=date(2024, 12, 31),
            initial_cash=1_000_000, final_equity=1_010_000,
            total_return=0.01, annualized_return=0.01, max_drawdown=0.02,
            sharpe_ratio=1.0, win_rate=0.5, trades=[], warnings=[],
        )

    monkeypatch.setattr("ashare.backtest.service.run_backtest_service", run_backtest_service)
    client = TestClient(web.app)
    overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    try:
        response = client.post(
            "/api/v1/backtests/runs",
            json={
                "start_date": "2024-01-01",
                "end_date": "2024-12-31",
                "strategy_name": "momentum",
                "strategy_params": {},
                "codes": ["sh600000"],
            },
            headers={"X-API-Key": API_KEY},
        )
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(overrides)

    assert response.status_code == 200
    assert captured == {"strategy_name": "momentum"}


def test_shared_api_key_cannot_list_detail_download_or_resume_private_backtest(
    monkeypatch, tmp_path: Path,
):
    from ashare.backtest.run_registry import BacktestRunRegistry

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    private_run = {
        "run_id": "private-run",
        "status": "failed",
        "config": {
            "strategy_name": "ml_stock_pool",
            "strategy_params": {"pool_id": "a" * 16, "horizon": 5},
        },
        "result": {},
        "checkpoint_path": str(tmp_path / "checkpoints" / "private-run.json"),
        "output_dir": str(tmp_path / "reports" / "private-run"),
    }
    public_run = {
        "run_id": "public-run",
        "status": "completed",
        "config": {"strategy_name": "momentum", "strategy_params": {}},
        "result": {"total_return": 0.1},
        "checkpoint_path": None,
        "output_dir": str(tmp_path / "reports" / "public-run"),
    }

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass
        def list_runs(self, status=None):
            return [private_run, public_run]
        def get_run(self, run_id):
            assert run_id == "private-run"
            return private_run

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry,
    )
    client = TestClient(web.app)
    overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    headers = {"X-API-Key": API_KEY}
    try:
        listed = client.get("/api/v1/backtests/runs", headers=headers)
        detail = client.get("/api/v1/backtests/runs/private-run", headers=headers)
        artifact = client.get(
            "/api/v1/backtests/runs/private-run/artifacts/summary.json",
            headers=headers,
        )
        resumed = client.post(
            "/api/v1/backtests/runs/private-run/resume", headers=headers,
        )
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(overrides)

    assert listed.status_code == 200
    assert listed.json()["items"] == []
    assert [detail.status_code, artifact.status_code, resumed.status_code] == [
        404, 404, 404,
    ]


def test_shared_api_key_cannot_read_or_resume_private_optimization_batch(
    monkeypatch, tmp_path: Path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    batch = {
        "batch": {
            "batch_id": "private-batch",
            "strategy_identity": {
                "strategy_name": "ml_stock_pool",
                "pool_id": "b" * 16,
                "horizon": 5,
            },
            "trial_records": [],
        },
        "result": {"status": "completed"},
    }

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass
        def get_optimization_batch(self, batch_id):
            assert batch_id == "private-batch"
            return batch
        def get_run(self, run_id):
            raise AssertionError("private batch identity must be rejected before trial lookup")

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry", FakeRegistry,
    )
    client = TestClient(web.app)
    overrides = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[web.require_compute_slot] = lambda: None
    headers = {"X-API-Key": API_KEY}
    resume_payload = {
        "backtest": {
            "start_date": "2024-01-01",
            "end_date": "2024-12-31",
            "strategy_name": "ml_stock_pool",
            "strategy_params": {"pool_id": "b" * 16, "horizon": 5},
            "codes": ["sh600000"],
        },
        "experiment_id": "private-batch-resume",
    }
    try:
        detail = client.get(
            "/api/v1/backtests/optimization-batches/private-batch",
            headers=headers,
        )
        resumed = client.post(
            "/api/v1/backtests/optimization-batches/private-batch/resume-registration",
            json=resume_payload,
            headers=headers,
        )
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(overrides)

    assert detail.status_code == 401
    assert resumed.status_code == 401


def test_completed_backtest_trade_preview_is_bounded_and_owner_checked(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    report_dir = tmp_path / "reports" / "run-456"
    report_dir.mkdir(parents=True)
    (report_dir / "trades.csv").write_text(
        "code,side,quantity,price,commission\n"
        "sh600000,buy,100,10.25,5\n"
        "sh600000,sell,100,11.10,5\n"
        "sz000001,buy,200,8.50,5\n",
        encoding="utf-8",
    )

    class FakeRegistry:
        def get_run(self, run_id):
            assert run_id == "run-456"
            return {
                "run_id": run_id,
                "metadata": {"owner_id": "owner-1"},
                "status": "completed",
                "config": {"strategy_name": "momentum", "strategy_params": {}},
                "output_dir": str(report_dir),
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
    )
    monkeypatch.setattr(web, "_assert_stock_pool_models_in_run_record", lambda record, user: None)
    client = TestClient(web.app)
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    try:
        response = client.get(
            "/api/v1/backtests/runs/run-456/trade-preview?artifact_name=trades.csv&offset=1&limit=1",
            headers={"X-API-Key": API_KEY},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
    assert response.status_code == 200
    payload = response.json()
    assert payload["headers"] == ["code", "side", "quantity", "price", "commission"]
    assert payload["items"] == [{
        "code": "sh600000", "side": "sell", "quantity": "100",
        "price": "11.10", "commission": "5",
    }]
    assert payload["offset"] == 1
    assert payload["has_more"] is True


def test_backtest_trade_preview_rejects_incomplete_runs(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    report_dir = tmp_path / "reports" / "run-789"
    report_dir.mkdir(parents=True)
    (report_dir / "trades.csv").write_text("code,side\nsh600000,buy\n", encoding="utf-8")

    class FakeRegistry:
        def get_run(self, run_id):
            return {
                "run_id": run_id, "metadata": {"owner_id": "owner-1"}, "status": "running",
                "config": {"strategy_name": "momentum", "strategy_params": {}}, "output_dir": str(report_dir),
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
    )
    monkeypatch.setattr(web, "_assert_stock_pool_models_in_run_record", lambda record, user: None)
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    try:
        response = TestClient(web.app).get(
            "/api/v1/backtests/runs/run-789/trade-preview",
            headers={"X-API-Key": API_KEY},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
    assert response.status_code == 409


def test_backtest_trade_preview_rejects_symlink_artifacts(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    report_dir = tmp_path / "reports" / "run-999"
    report_dir.mkdir(parents=True)
    outside = tmp_path / "outside.csv"
    outside.write_text("code\nsh600000\n", encoding="utf-8")
    (report_dir / "trades.csv").symlink_to(outside)

    class FakeRegistry:
        def get_run(self, run_id):
            return {
                "run_id": run_id, "status": "completed",
                "config": {}, "output_dir": str(report_dir),
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
    )
    monkeypatch.setattr(web, "_assert_stock_pool_models_in_run_record", lambda record, user: None)
    response = TestClient(web.app).get(
        "/api/v1/backtests/runs/run-999/trade-preview",
        headers={"X-API-Key": API_KEY},
    )
    assert response.status_code == 404
