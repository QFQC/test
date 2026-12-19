from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

import ashare.backtest.engine as engine
from ashare.backtest.models import BacktestConfig
from ashare.backtest.optimization import optimize_parameters
from ashare.backtest.optimization_report import export_optimization_report
from ashare.backtest.robustness import (
    analyze_regime_performance,
    analyze_return_distribution,
    analyze_rolling_stability,
    run_robustness_scenarios,
)
from ashare.backtest.robustness_report import export_robustness_report


def _config():
    return BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 6, 30),
        strategy_name="research_test",
        initial_cash=1000.0,
    )


def _result():
    return SimpleNamespace(
        initial_cash=100.0,
        equity_curve=[
            {"trade_date": "2025-01-02", "equity": 90.0},
            {"trade_date": "2025-01-03", "equity": 81.0},
            {"trade_date": "2025-01-06", "equity": 90.0},
            {"trade_date": "2025-01-07", "equity": 81.0},
        ],
    )


@pytest.mark.parametrize("bad_value", [Decimal("NaN"), Decimal("Infinity"), Decimal("1.25")])
def test_optimizer_rejects_unsupported_or_unrepresentable_numeric_candidates(bad_value):
    with pytest.raises(ValueError):
        optimize_parameters(_config(), {"threshold": [bad_value]})


@pytest.mark.parametrize("bad_value", [Decimal("NaN"), Decimal("-Infinity"), Decimal("1.25")])
def test_robustness_scenarios_reject_non_finite_and_unrepresentable_numeric_candidates(bad_value):
    with pytest.raises(ValueError):
        run_robustness_scenarios(
            _config(), parameter_scenarios={"threshold": [bad_value]},
            cost_multipliers=[1.0], slippage_multipliers=[1.0],
        )


def test_return_distribution_reports_empirical_var_cvar_and_loss_streak():
    report = analyze_return_distribution(_result(), tail_probability=0.4)
    assert report["observations"] == 4
    assert report["historical_var"] == pytest.approx(-0.10)
    assert report["historical_cvar"] == pytest.approx(-0.10)
    assert report["max_consecutive_loss_days"] == 2


def test_rolling_stability_and_regime_ranges_are_consistent():
    result = _result()
    rolling = analyze_rolling_stability(result, window=2)
    assert rolling["window_count"] == 2
    assert rolling["windows"][0]["observations"] == 2

    regimes = analyze_regime_performance(
        result,
        {
            "weak": ["2025-01-02", "2025-01-03"],
            "rebound": ["2025-01-06", "2025-01-07"],
        },
    )
    assert [row["status"] for row in regimes["periods"]] == ["ok", "ok"]
    with pytest.raises(ValueError, match="重叠"):
        analyze_regime_performance(
            result,
            {
                "a": ["2025-01-02", "2025-01-06"],
                "b": ["2025-01-06", "2025-01-07"],
            },
        )


def test_robustness_scenarios_run_only_explicit_isolated_config_variants(monkeypatch):
    calls = []

    def fake_run(config):
        calls.append(config)
        return SimpleNamespace(
            total_return=0.1,
            annualized_return=0.2,
            max_drawdown=-0.1,
            sharpe_ratio=1.0,
            win_rate=0.5,
            profit_loss_ratio=1.5,
            final_equity=1100.0,
            trades=[{"pnl": 100.0}],
        )

    monkeypatch.setattr(engine, "run_backtest", fake_run)
    result = run_robustness_scenarios(
        _config(),
        parameter_scenarios={"fast": [5, 10]},
        cost_multipliers=[1.0, 2.0],
        slippage_multipliers=[1.0],
        max_runs=4,
    )
    assert result["scenario_count"] == 4
    assert result["successful_runs"] == 4
    assert len(calls) == 4
    cost_runs = [config for config in calls if config.strategy_params.get("fast") is None]
    assert sorted(config.commission_rate for config in cost_runs) == pytest.approx(
        [0.0003, 0.0006]
    )


def test_optimization_and_robustness_reports_export_json_and_csv(tmp_path):
    optimization = {
        "method": "grid_search",
        "results": [
            {"trial": 1, "params": {"fast": 5}, "status": "ok", "score": 1.2},
        ],
    }
    optimization_dir = export_optimization_report(optimization, tmp_path / "optimization")
    assert (optimization_dir / "optimization_summary.json").is_file()
    assert (optimization_dir / "optimization_trials.csv").is_file()

    robustness = {
        "method": "result_diagnostics",
        "results": [{"scenario": "base", "status": "ok", "total_return": 0.1}],
        "rolling_stability": {
            "windows": [{"start_date": "2025-01-02", "end_date": "2025-01-03",
                         "total_return": 0.1}],
        },
        "regime_performance": {
            "periods": [{"regime": "weak", "status": "ok", "total_return": -0.1}],
        },
    }
    robustness_dir = export_robustness_report(robustness, tmp_path / "robustness")
    assert (robustness_dir / "robustness_summary.json").is_file()
    assert (robustness_dir / "robustness_details.csv").is_file()
    assert (robustness_dir / "rolling_stability.csv").is_file()
    assert (robustness_dir / "regime_performance.csv").is_file()


def test_optimizer_rejects_integer_too_large_for_float_conversion():
    from ashare.backtest.optimization import _normalize_space

    with pytest.raises(ValueError, match="无效数值"):
        _normalize_space({"threshold": [10 ** 10000]})


def test_robustness_rejects_integer_too_large_for_float_conversion():
    from ashare.backtest.robustness import _finite_number

    with pytest.raises(ValueError, match="有限数值"):
        _finite_number(10 ** 10000, "test_value")



def test_walk_forward_report_preserves_train_and_test_data_fingerprints(tmp_path):
    import csv

    result = {
        "method": "walk_forward",
        "folds": [{
            "fold": 1,
            "status": "ok",
            "train_period": ["2025-01-01", "2025-03-31"],
            "test_period": ["2025-04-01", "2025-04-30"],
            "optimization": {
                "data_fingerprint": "a" * 64,
                "best_metrics": {"input_fingerprint": "b" * 64},
                "results": [],
            },
            "selected_params": {"fast": 5},
            "test_metrics": {
                "data_fingerprint": "c" * 64,
                "input_fingerprint": "d" * 64,
                "total_return": 0.1,
            },
        }],
    }

    directory = export_optimization_report(result, tmp_path / "walk-forward")
    with (directory / "walk_forward_folds.csv").open(
        encoding="utf-8-sig", newline=""
    ) as stream:
        row = next(csv.DictReader(stream))

    assert row["train_data_fingerprint"] == "a" * 64
    assert row["train_input_fingerprint"] == "b" * 64
    assert row["test_data_fingerprint"] == "c" * 64
    assert row["test_input_fingerprint"] == "d" * 64
