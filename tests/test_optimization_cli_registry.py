import json
from datetime import date
from pathlib import Path

import pytest

import run_backtest_optimization as cli


def test_optimizer_cli_registers_batch_when_experiment_store_is_requested(tmp_path, monkeypatch, capsys):
    search_path = tmp_path / "space.json"
    search_path.write_text(json.dumps({"fast": [5, 10]}), encoding="utf-8")
    config = object()
    monkeypatch.setattr(cli, "load_backtest_config", lambda *args, **kwargs: config)
    captured = {}

    def fake_registered(base_config, parameter_space, **kwargs):
        captured.update({
            "base_config": base_config,
            "parameter_space": parameter_space,
            **kwargs,
        })
        return {
            "result": {
                "method": "grid_search",
                "best_params": {"fast": 10},
                "best_metrics": {"sharpe_ratio": 1.5},
                "total_combinations": 2,
                "successful_runs": 2,
            },
            "batch": {
                "batch_id": "batch-123",
                "experiment_id": "exp-123",
                "registration_status": "completed",
            },
        }

    monkeypatch.setattr(cli, "run_registered_optimization", fake_registered)
    code = cli.main([
        "--search-space", str(search_path),
        "--task-store", str(tmp_path / "tasks"),
        "--experiment-id", "exp-123",
        "--batch-id", "batch-123",
        "--tags", "research,weekly",
        "--notes", "holdout candidate selection",
    ])

    output = json.loads(capsys.readouterr().out)
    assert code == 0
    assert captured["base_config"] is config
    assert captured["parameter_space"] == {"fast": [5, 10]}
    assert captured["method"] == "grid_search"
    assert captured["experiment_id"] == "exp-123"
    assert captured["batch_id"] == "batch-123"
    assert captured["tags"] == ["research", "weekly"]
    assert output["batch_id"] == "batch-123"
    assert output["registration_status"] == "completed"


def test_optimizer_cli_rejects_incomplete_experiment_registry_options(tmp_path):
    search_path = tmp_path / "space.json"
    search_path.write_text('{"fast": [5]}', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        cli.main(["--search-space", str(search_path), "--task-store", str(tmp_path / "tasks")])
    assert exc.value.code == 2


def test_optimizer_cli_runs_grid_search_without_creating_registry(tmp_path, monkeypatch, capsys):
    search_path = tmp_path / "space.json"
    search_path.write_text('{"fast": [5]}', encoding="utf-8")
    monkeypatch.setattr(cli, "load_backtest_config", lambda *args, **kwargs: object())
    calls = []

    def fake_optimize(config, space, **kwargs):
        calls.append((config, space, kwargs))
        return {
            "method": "grid_search",
            "best_params": {"fast": 5},
            "best_metrics": {"sharpe_ratio": 1.0},
            "total_combinations": 1,
            "successful_runs": 1,
        }

    monkeypatch.setattr(cli, "optimize_parameters", fake_optimize)
    code = cli.main(["--search-space", str(search_path)])
    output = json.loads(capsys.readouterr().out)
    assert code == 0
    assert len(calls) == 1
    assert output["best_params"] == {"fast": 5}
    assert "batch_id" not in output
