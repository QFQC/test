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
    assert detail.status_code == 200
    assert detail.json()["artifacts"] == []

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


@pytest.mark.parametrize("identity_key", ["pool_id", " horizon ", "pool_id "])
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
        parameter_space={identity_key: ["b" * 16] if identity_key.strip() == "pool_id" else [10]},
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
                "status": "completed",
                "output_dir": str(report_dir),
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
    )
    response = TestClient(web.app).get(
        "/api/v1/backtests/runs/run-123/artifacts/summary.json",
        headers={"X-API-Key": API_KEY},
    )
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
