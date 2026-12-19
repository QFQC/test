from ashare.backtest.optimization_report import export_optimization_report


def test_reexport_without_trials_removes_stale_trial_csv(tmp_path):
    export_optimization_report(
        {"method": "grid_search", "results": [{"trial": 1, "params": {"fast": 5}}]},
        tmp_path,
    )
    stale = tmp_path / "optimization_trials.csv"
    assert stale.is_file()

    export_optimization_report({"method": "grid_search", "results": []}, tmp_path)

    assert not stale.exists()
    assert (tmp_path / "optimization_summary.json").is_file()


def test_reexport_without_folds_removes_stale_walk_forward_csv(tmp_path):
    export_optimization_report(
        {"method": "walk_forward", "folds": [{"fold": 1, "status": "ok"}]},
        tmp_path,
    )
    stale = tmp_path / "walk_forward_folds.csv"
    assert stale.is_file()

    export_optimization_report({"method": "grid_search", "results": []}, tmp_path)

    assert not stale.exists()
