from datetime import date
from types import SimpleNamespace

import pytest

from ashare.backtest.models import BacktestConfig, BacktestError
import ashare.backtest.optimization as optimization
import ashare.backtest.engine as engine
from ashare.backtest.optimization import (
    optimize_parameters,
    optimize_with_holdout,
    walk_forward_validation,
)


def _config():
    return BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 6, 30),
        strategy_name="test_strategy",
        initial_cash=10_000.0,
    )


def _result(score=1.0, total_return=0.1):
    return SimpleNamespace(
        total_return=total_return,
        annualized_return=0.2,
        max_drawdown=-0.1,
        sharpe_ratio=score,
        win_rate=0.5,
        profit_loss_ratio=1.5,
        final_equity=11_000.0,
        trades=[{"pnl": 100.0}],
        metadata={"fill_count": 1, "input_fingerprint": "test", "data_fingerprint": "a" * 64},
    )


def test_grid_search_is_deterministic_and_selects_best_objective(monkeypatch):
    calls = []

    def fake_run(config):
        calls.append(config)
        fast = config.strategy_params["fast"]
        return _result(score=float(fast), total_return=fast / 100.0)

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    result = optimize_parameters(
        _config(), {"fast": [1, 2], "slow": [10]},
        objective="sharpe_ratio", max_combinations=5,
    )

    assert result["total_combinations"] == 2
    assert result["successful_runs"] == 2
    assert result["best_params"] == {"fast": 2, "slow": 10}
    assert len(calls) == 2


def test_grid_search_filters_trials_with_too_few_closed_trades(monkeypatch):
    monkeypatch.setattr(
        engine, "run_backtest",
        lambda config: SimpleNamespace(**{
            **_result().__dict__,
            "trades": [],
        }),
    )
    result = optimize_parameters(
        _config(), {"fast": [1]}, min_closed_trades=1,
    )

    assert result["best_params"] is None
    assert result["results"][0]["status"] == "filtered_min_trades"


def test_holdout_runs_selected_parameters_once_on_disjoint_test_period(monkeypatch):
    calls = []

    def fake_run(config):
        calls.append(config)
        fast = config.strategy_params.get("fast", 0)
        return _result(score=float(fast or 1), total_return=0.05)

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    result = optimize_with_holdout(
        _config(), {"fast": [1, 2]},
        train_end=date(2025, 3, 31),
        objective="sharpe_ratio",
    )

    assert result["selected_params"] == {"fast": 2}
    assert result["train_period"] == ["2025-01-01", "2025-03-31"]
    assert result["test_period"] == ["2025-04-01", "2025-06-30"]
    assert calls[-1].start_date == date(2025, 4, 1)
    assert calls[-1].end_date == date(2025, 6, 30)
    assert calls[-1].strategy_params["fast"] == 2


def test_walk_forward_test_windows_do_not_overlap(monkeypatch):
    calls = []

    def fake_run(config):
        calls.append(config)
        return _result(score=1.0, total_return=0.02)

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    result = walk_forward_validation(
        _config(), {"fast": [1]},
        train_window_days=60,
        test_window_days=30,
        step_days=30,
    )

    periods = [fold["test_period"] for fold in result["folds"]]
    assert result["successful_folds"] == len(result["folds"])
    assert result["oos_compounded_return_complete"] is True
    assert result["oos_compounded_return"] == pytest.approx((1.02 ** len(periods)) - 1)
    assert result["all_folds_successful"] is True
    assert result["oos_closed_trade_count"] == len(periods)
    assert result["oos_fold_metric_summary"]["profit_loss_ratio"]["mean"] == pytest.approx(1.5)
    for previous, current in zip(periods, periods[1:]):
        assert date.fromisoformat(previous[1]) < date.fromisoformat(current[0])


def test_walk_forward_does_not_compound_across_failed_folds(monkeypatch):
    def fake_run(config):
        if config.start_date == date(2025, 3, 2):
            raise RuntimeError("simulated OOS failure")
        return _result(score=1.0, total_return=0.02)

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    result = walk_forward_validation(
        _config(), {"fast": [1]},
        train_window_days=60,
        test_window_days=30,
        step_days=30,
    )

    assert result["failed_folds"] >= 1
    assert result["oos_compounded_return_complete"] is False
    assert result["oos_compounded_return"] is None
    assert result["all_folds_successful"] is False
    assert result["oos_closed_trade_count"] == result["successful_folds"]


def test_walk_forward_does_not_compound_across_gapped_test_windows(monkeypatch):
    monkeypatch.setattr(engine, "run_backtest", lambda config: _result(score=1.0, total_return=0.02))
    result = walk_forward_validation(
        _config(), {"fast": [1]},
        train_window_days=60,
        test_window_days=30,
        step_days=45,
    )

    assert result["successful_folds"] >= 2
    assert result["oos_compounded_return_complete"] is False
    assert result["oos_compounded_return"] is None


def test_grid_search_aborts_when_data_fingerprint_changes_between_trials(monkeypatch):
    calls = 0

    def fake_run(config):
        nonlocal calls
        calls += 1
        fingerprint = "a" * 64 if calls == 1 else "b" * 64
        result = _result(score=float(config.strategy_params["fast"]))
        result.metadata["data_fingerprint"] = fingerprint
        return result

    monkeypatch.setattr(engine, "run_backtest", fake_run)

    with pytest.raises(BacktestError, match="数据输入版本变化"):
        optimize_parameters(_config(), {"fast": [1, 2]})


def test_grid_search_persists_completed_trials_and_resumes_remaining_work(tmp_path, monkeypatch):
    calls = []
    interrupted = False

    def fake_run(config, **kwargs):
        nonlocal interrupted
        fast = config.strategy_params["fast"]
        calls.append(fast)
        if fast == 2 and not interrupted:
            interrupted = True
            raise KeyboardInterrupt("simulated process stop")
        return _result(score=float(fast))

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    checkpoint_dir = tmp_path / "optimization"
    with pytest.raises(KeyboardInterrupt, match="simulated process stop"):
        optimize_parameters(
            _config(), {"fast": [1, 2, 3]}, checkpoint_dir=checkpoint_dir,
        )

    result = optimize_parameters(
        _config(), {"fast": [1, 2, 3]}, checkpoint_dir=checkpoint_dir, resume=True,
    )
    assert calls == [1, 2, 2, 3]
    assert [row["trial"] for row in result["results"]] == [1, 2, 3]
    assert result["successful_runs"] == 3


def test_grid_search_resume_rejects_changed_search_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "run_backtest", lambda config, **kwargs: _result())
    checkpoint_dir = tmp_path / "optimization"
    optimize_parameters(
        _config(), {"fast": [1]}, checkpoint_dir=checkpoint_dir,
    )
    with pytest.raises(BacktestError, match="配置/参数空间不一致"):
        optimize_parameters(
            _config(), {"fast": [2]}, checkpoint_dir=checkpoint_dir, resume=True,
        )


def test_grid_search_retries_trial_with_engine_checkpoint_after_runtime_interruption(tmp_path, monkeypatch):
    calls = []
    interrupted = False

    def fake_run(config, **kwargs):
        nonlocal interrupted
        calls.append(config.strategy_params["fast"])
        checkpoint_path = kwargs.get("checkpoint_path")
        if checkpoint_path is not None:
            checkpoint_path.write_text("engine checkpoint", encoding="utf-8")
        if not interrupted:
            interrupted = True
            raise RuntimeError("simulated interrupted engine run")
        return _result(score=float(config.strategy_params["fast"]))

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    checkpoint_dir = tmp_path / "optimization"
    first = optimize_parameters(
        _config(), {"fast": [1, 2]}, checkpoint_dir=checkpoint_dir,
    )
    # An interrupted checkpoint blocks later trials in this invocation;
    # resume retries the interrupted trial before advancing to trial 2.
    assert first["successful_runs"] == 0
    assert first["results"][0]["status"] == "interrupted"
    assert calls == [1]

    resumed = optimize_parameters(
        _config(), {"fast": [1, 2]}, checkpoint_dir=checkpoint_dir, resume=True,
    )
    assert calls == [1, 1, 2]
    assert resumed["successful_runs"] == 2
    assert [row["trial"] for row in resumed["results"]] == [1, 2]


def test_holdout_resumes_oos_test_without_repeating_training(tmp_path, monkeypatch):
    calls = []
    interrupted = False

    def fake_run(config, **kwargs):
        nonlocal interrupted
        calls.append((config.start_date, kwargs.get("resume_from")))
        checkpoint_path = kwargs.get("checkpoint_path")
        if config.start_date == date(2025, 4, 1):
            if checkpoint_path is not None:
                checkpoint_path.write_text("oos checkpoint", encoding="utf-8")
            if not interrupted:
                interrupted = True
                raise RuntimeError("simulated OOS interruption")
        return _result(score=float(config.strategy_params.get("fast", 1)))

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    checkpoint_dir = tmp_path / "holdout"
    with pytest.raises(RuntimeError, match="simulated OOS interruption"):
        optimize_with_holdout(
            _config(), {"fast": [1, 2]}, train_end=date(2025, 3, 31),
            checkpoint_dir=checkpoint_dir,
        )

    result = optimize_with_holdout(
        _config(), {"fast": [1, 2]}, train_end=date(2025, 3, 31),
        checkpoint_dir=checkpoint_dir, resume=True,
    )
    assert len(calls) == 4
    assert calls[-1][0] == date(2025, 4, 1)
    assert calls[-1][1] == checkpoint_dir / "holdout-test.checkpoint.json"
    assert result["selected_params"] == {"fast": 2}
    assert result["test_metrics"]["data_fingerprint"] == "a" * 64


def test_walk_forward_resumes_interrupted_fold_without_repeating_training(tmp_path, monkeypatch):
    calls = []
    interrupted = False

    def fake_run(config, **kwargs):
        nonlocal interrupted
        run_id = kwargs.get("run_id", "")
        calls.append((run_id, kwargs.get("resume_from")))
        checkpoint_path = kwargs.get("checkpoint_path")
        if checkpoint_path is not None:
            checkpoint_path.write_text("checkpoint", encoding="utf-8")
        if run_id.startswith("wf-") and not interrupted:
            interrupted = True
            raise RuntimeError("simulated fold OOS interruption")
        return _result(score=float(config.strategy_params.get("fast", 1)))

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    checkpoint_dir = tmp_path / "walk-forward"
    kwargs = {
        "train_window_days": 60,
        "test_window_days": 30,
        "step_days": 30,
        "checkpoint_dir": checkpoint_dir,
    }
    with pytest.raises(RuntimeError, match="simulated fold OOS interruption"):
        walk_forward_validation(_config(), {"fast": [1, 2]}, **kwargs)

    result = walk_forward_validation(
        _config(), {"fast": [1, 2]}, **kwargs, resume=True,
    )
    first_fold_training_ids = [
        run_id for run_id, _ in calls
        if run_id.startswith("opt-")
    ][:2]
    assert len(first_fold_training_ids) == 2
    assert all(sum(1 for run_id, _ in calls if run_id == expected) == 1
               for expected in first_fold_training_ids)
    first_fold_oos = [item for item in calls if item[0].startswith("wf-")]
    assert first_fold_oos[0][1] is None
    assert first_fold_oos[1][1] == checkpoint_dir / "fold-001" / "test.checkpoint.json"
    assert result["successful_folds"] == result["fold_count"]



def test_grid_search_preserves_trial_error_when_config_replacement_fails(monkeypatch):
    def fail_replace(*args, **kwargs):
        raise ValueError("invalid strategy parameter configuration")

    monkeypatch.setattr(optimization, "replace", fail_replace)

    result = optimize_parameters(_config(), {"fast": [1]})

    assert result["successful_runs"] == 0
    assert result["results"][0]["status"] == "failed"
    assert "invalid strategy parameter configuration" in result["results"][0]["error"]


@pytest.mark.parametrize(
    "persist",
    [optimization._persist_grid_state, optimization._persist_json_state],
)
def test_optimization_state_persistence_syncs_file_and_parent_directory(
    tmp_path, monkeypatch, persist
):
    calls = []
    real_fsync = optimization.os.fsync

    def recording_fsync(descriptor):
        calls.append(optimization.os.fstat(descriptor).st_mode)
        return real_fsync(descriptor)

    monkeypatch.setattr(optimization.os, "fsync", recording_fsync)
    target = tmp_path / "nested" / "optimization-state.json"
    target.parent.mkdir()

    if persist is optimization._persist_grid_state:
        persist(target, "identity", 1, [], None)
    else:
        persist(target, {"schema_version": 1, "status": "running"})

    assert target.is_file()
    assert len(calls) == 2


def test_metric_snapshot_preserves_backtest_data_provenance():
    from types import SimpleNamespace
    from ashare.backtest.optimization import _metric_snapshot

    result = SimpleNamespace(
        total_return=0.12,
        annualized_return=0.18,
        max_drawdown=0.08,
        sharpe_ratio=1.1,
        win_rate=0.55,
        profit_loss_ratio=1.3,
        final_equity=112000,
        trades=[],
        metadata={
            "data_quality_passed": True,
            "point_in_time_fundamentals": False,
        },
    )
    snapshot = _metric_snapshot(result)

    assert snapshot["data_quality_passed"] is True
    assert snapshot["point_in_time_fundamentals"] is False
