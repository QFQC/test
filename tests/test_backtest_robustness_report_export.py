from ashare.backtest.robustness_report import export_robustness_report


def test_reexport_removes_stale_robustness_csv_artifacts(tmp_path):
    export_robustness_report(
        {
            "results": [{"scenario": "baseline", "return": 0.1}],
            "rolling_stability": {"windows": [{"window": 5, "sharpe": 1.2}]},
            "regime_performance": {"periods": [{"regime": "bull", "return": 0.2}]},
        },
        tmp_path,
    )
    expected = (
        "robustness_details.csv",
        "rolling_stability.csv",
        "regime_performance.csv",
    )
    assert all((tmp_path / name).is_file() for name in expected)

    export_robustness_report(
        {
            "results": [],
            "rolling_stability": {"windows": []},
            "regime_performance": {"periods": []},
        },
        tmp_path,
    )

    assert all(not (tmp_path / name).exists() for name in expected)
    assert (tmp_path / "robustness_summary.json").is_file()
