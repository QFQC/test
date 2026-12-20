from datetime import date
import json

import pytest

from ashare.backtest.models import BacktestConfig, BacktestError
from ashare.backtest.run_registry import BacktestRunRegistry


def _config():
    return BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        strategy_name="registry_research_test",
        initial_cash=100_000.0,
    )


def _trial(trial, status="ok", score=1.0):
    row = {"trial": trial, "params": {"fast": trial}, "status": status}
    if status == "ok":
        row.update({"score": score, "total_return": 0.1})
    else:
        row["error"] = "simulated failed trial"
    return row


def test_finalized_run_record_cannot_be_mutated_without_explicit_resume(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    registry.create_run(run_id="immutable-run", config=_config())
    registry.update_run(
        "immutable-run", status="completed",
        result={"total_return": 0.25},
        output_dir=tmp_path / "reports",
    )

    with pytest.raises(BacktestError, match="终态记录不可修改"):
        registry.update_run("immutable-run", result={"total_return": 0.99})

    record = registry.get_run("immutable-run")
    assert record["status"] == "completed"
    assert record["result"]["total_return"] == 0.25


def test_grid_holdout_and_walk_forward_batches_register_all_linked_trials(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    config = _config()

    grid = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [_trial(1), _trial(2, "failed")],
        "total_combinations": 2,
        "successful_runs": 1,
        "failed_or_filtered_runs": 1,
    }
    holdout = {
        "method": "holdout",
        "objective": "sharpe_ratio",
        "train_period": ["2025-01-01", "2025-06-30"],
        "test_period": ["2025-07-01", "2025-12-31"],
        "optimization": {"results": [_trial(1)]},
        "selected_params": {"fast": 1},
        "test_metrics": {"total_return": 0.05, "input_fingerprint": "oos-data"},
    }
    walk_forward = {
        "method": "walk_forward",
        "objective": "sharpe_ratio",
        "folds": [
            {
                "fold": 1,
                "status": "ok",
                "train_period": ["2025-01-01", "2025-03-31"],
                "test_period": ["2025-04-01", "2025-05-31"],
                "optimization": {"results": [_trial(1)]},
                "selected_params": {"fast": 1},
                "test_metrics": {"total_return": 0.02, "input_fingerprint": "fold-1"},
            },
            {
                "fold": 2,
                "status": "failed",
                "train_period": ["2025-02-01", "2025-04-30"],
                "test_period": ["2025-05-01", "2025-06-30"],
                "optimization": {"results": [_trial(2)]},
                "selected_params": None,
                "error": "no valid in-sample parameters",
            },
        ],
    }

    batches = []
    for batch_id, result in (
        ("grid-batch", grid),
        ("holdout-batch", holdout),
        ("walk-batch", walk_forward),
    ):
        batches.append(registry.register_optimization_result(
            result=result, base_config=config, experiment_id="research-exp",
            batch_id=batch_id, tags=["research"],
        ))

    assert [batch["registration_status"] for batch in batches] == [
        "completed", "completed", "completed",
    ]
    assert [len(batch["trial_records"]) for batch in batches] == [2, 2, 4]
    audit = registry.audit_registry(strict=True)
    assert audit["ok"] is True
    assert audit["strict_ok"] is True
    assert audit["summary"] == {
        "runs": 8, "experiments": 1, "optimization_batches": 3,
        "errors": 0, "warnings": 0,
    }


def test_registry_audit_detects_missing_trial_record_and_changed_result(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    result = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [_trial(1), _trial(2)],
    }
    batch = registry.register_optimization_result(
        result=result, base_config=_config(), experiment_id="exp-a",
        batch_id="batch-a",
    )
    path = registry.optimization_batches_dir / "batch-a.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["batch"]["trial_records"].pop()
    payload["result"]["results"][0]["score"] = 9.0
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    audit = registry.audit_registry()
    codes = {item["code"] for item in audit["issues"]}
    assert "batch_trial_count_mismatch" in codes
    assert "batch_result_fingerprint_mismatch" in codes
    assert audit["ok"] is False


def test_interrupted_optimization_registration_remains_visible_as_incomplete(tmp_path, monkeypatch):
    registry = BacktestRunRegistry(tmp_path)
    original_create_run = registry.create_run
    calls = 0

    def fail_second_create(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated interruption")
        return original_create_run(*args, **kwargs)

    monkeypatch.setattr(registry, "create_run", fail_second_create)
    result = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [_trial(1), _trial(2)],
    }
    with pytest.raises(RuntimeError, match="simulated interruption"):
        registry.register_optimization_result(
            result=result, base_config=_config(), experiment_id="exp-interrupted",
            batch_id="batch-interrupted",
        )

    incomplete = registry.get_optimization_batch("batch-interrupted")["batch"]
    assert incomplete["registration_status"] == "registering"
    assert len(incomplete["trial_records"]) == 1

    resumed = registry.register_optimization_result(
        result=result, base_config=_config(), experiment_id="exp-interrupted",
        batch_id="batch-interrupted",
    )
    assert resumed["registration_status"] == "completed"
    assert len(resumed["trial_records"]) == 2
    assert registry.register_optimization_result(
        result=result, base_config=_config(), experiment_id="exp-interrupted",
        batch_id="batch-interrupted",
    ) == resumed

    audit = registry.audit_registry(strict=True)
    assert audit["ok"] is True
    assert audit["strict_ok"] is True
    assert audit["summary"]["runs"] == 2



def test_interrupted_batch_recovery_rejects_changed_input(tmp_path, monkeypatch):
    registry = BacktestRunRegistry(tmp_path)
    original_create_run = registry.create_run

    def interrupt(*args, **kwargs):
        original_create_run(*args, **kwargs)
        raise RuntimeError("stop after durable run creation")

    monkeypatch.setattr(registry, "create_run", interrupt)
    result = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [_trial(1)],
    }
    with pytest.raises(RuntimeError, match="stop after durable run creation"):
        registry.register_optimization_result(
            result=result, base_config=_config(), experiment_id="exp-recovery",
            batch_id="batch-recovery",
        )

    monkeypatch.setattr(registry, "create_run", original_create_run)
    changed = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [_trial(1, score=9.0)],
    }
    with pytest.raises(BacktestError, match="内容与历史记录不一致"):
        registry.register_optimization_result(
            result=changed, base_config=_config(), experiment_id="exp-recovery",
            batch_id="batch-recovery",
        )


def test_batch_ids_with_shared_prefix_generate_distinct_trial_run_ids(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    result = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [_trial(1)],
    }
    prefix = "shared-batch-prefix-1234567890"
    assert len(prefix) == 30
    first = registry.register_optimization_result(
        result=result, base_config=_config(), experiment_id="exp-shared-prefix",
        batch_id=prefix + "-first",
    )
    second = registry.register_optimization_result(
        result=result, base_config=_config(), experiment_id="exp-shared-prefix",
        batch_id=prefix + "-second",
    )

    first_run_id = first["trial_records"][0]["run_id"]
    second_run_id = second["trial_records"][0]["run_id"]
    assert first_run_id != second_run_id
    assert registry.get_run(first_run_id)["metadata"]["batch_id"] == prefix + "-first"
    assert registry.get_run(second_run_id)["metadata"]["batch_id"] == prefix + "-second"



def test_registry_audit_detects_run_missing_from_completed_batch_manifest(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    result = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [_trial(1)],
    }
    registry.register_optimization_result(
        result=result,
        base_config=_config(),
        experiment_id="exp-reverse-link",
        batch_id="batch-reverse-link",
    )
    registry.create_run(
        run_id="unlisted-batch-run",
        config=_config(),
        experiment_id="exp-reverse-link",
        metadata={"batch_id": "batch-reverse-link"},
    )

    audit = registry.audit_registry()
    assert audit["ok"] is False
    assert any(
        item["code"] == "unlisted_batch_trial_run"
        and item["run_id"] == "unlisted-batch-run"
        for item in audit["issues"]
    )



def test_interrupted_optimization_trial_is_not_registered_as_completed(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    result = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [{
            "trial": 1,
            "params": {"fast": 5},
            "status": "interrupted",
            "error": "engine checkpoint retained after interruption",
        }],
    }

    batch = registry.register_optimization_result(
        result=result,
        base_config=_config(),
        experiment_id="exp-interrupted-trial",
        batch_id="batch-interrupted-trial",
    )

    assert batch["registration_status"] == "completed"
    assert len(batch["trial_records"]) == 1
    run = registry.get_run(batch["trial_records"][0]["run_id"])
    assert run["status"] == "failed"
    assert run["metadata"]["trial_status"] == "interrupted"
    audit = registry.audit_registry(strict=True)
    assert audit["ok"] is True
    assert audit["summary"]["errors"] == 0



def test_optimization_batch_persists_stock_pool_strategy_identity(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    config = BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        strategy_name="ml_stock_pool",
        strategy_params={"pool_id": "a" * 16, "horizon": 10},
        initial_cash=100_000.0,
    )
    result = {
        "method": "grid_search",
        "objective": "sharpe_ratio",
        "results": [_trial(1)],
    }

    batch = registry.register_optimization_result(
        result=result,
        base_config=config,
        experiment_id="stock-pool-exp",
        batch_id="stock-pool-batch",
    )

    assert batch["strategy_identity"] == {
        "strategy_name": "ml_stock_pool",
        "pool_id": "a" * 16,
        "horizon": 10,
    }
    persisted = registry.get_optimization_batch("stock-pool-batch")["batch"]
    assert persisted["strategy_identity"] == batch["strategy_identity"]

    path = registry.optimization_batches_dir / "stock-pool-batch.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["batch"]["strategy_identity"] = {"strategy_name": "momentum"}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(BacktestError, match="内容与历史记录不一致"):
        registry.register_optimization_result(
            result=result,
            base_config=config,
            experiment_id="stock-pool-exp",
            batch_id="stock-pool-batch",
        )
