from types import SimpleNamespace

from ashare.backtest.report import export_result_bundle


def _result(metadata):
    return SimpleNamespace(
        strategy_name="test",
        initial_cash=100000,
        final_equity=100000,
        total_return=0,
        equity_curve=[],
        trades=[],
        orders=[],
        daily_positions=[],
        metadata=metadata,
        to_dict=lambda: {"metadata": metadata},
    )


def test_reexport_removes_stale_optional_backtest_csvs(tmp_path):
    export_result_bundle(
        _result({
            "daily_portfolio_risk": [{"trade_date": "2026-12-18", "volatility": 0.1}],
            "trade_attribution_by_industry": [{"industry": "bank", "pnl": 100}],
        }),
        tmp_path,
    )
    risk = tmp_path / "daily_portfolio_risk.csv"
    attribution = tmp_path / "trade_attribution_by_industry.csv"
    assert risk.is_file()
    assert attribution.is_file()

    export_result_bundle(_result({}), tmp_path)

    assert not risk.exists()
    assert not attribution.exists()
    assert (tmp_path / "summary.json").is_file()
