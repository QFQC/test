from types import SimpleNamespace

import pytest

from ashare.backtest.robustness import analyze_backtest_robustness


def test_robustness_overall_metrics_include_initial_cash_baseline():
    result = SimpleNamespace(
        initial_cash=1000.0,
        equity_curve=[
            {"trade_date": "2025-01-02", "equity": 900.0},
            {"trade_date": "2025-01-03", "equity": 990.0},
            {"trade_date": "2025-01-06", "equity": 990.0},
        ],
    )

    report = analyze_backtest_robustness(result, rolling_window=2)

    assert report["overall_metrics"]["total_return"] == pytest.approx(-0.01)
    assert report["overall_metrics"]["max_drawdown"] == pytest.approx(-0.10)
    assert report["overall_metrics"]["observations"] == 3
    assert report["return_distribution"]["daily_worst_return"] == pytest.approx(-0.10)
    assert report["return_distribution"]["observations"] == 3


def test_robustness_falls_back_when_result_has_no_initial_cash_field():
    result = SimpleNamespace(equity_curve=[
        {"trade_date": "2025-01-02", "equity": 100.0},
        {"trade_date": "2025-01-03", "equity": 110.0},
        {"trade_date": "2025-01-06", "equity": 105.0},
    ])

    report = analyze_backtest_robustness(result, rolling_window=2)

    assert report["overall_metrics"]["total_return"] == pytest.approx(0.05)


def test_robustness_rejects_invalid_initial_cash():
    result = SimpleNamespace(
        initial_cash=0,
        equity_curve=[
            {"trade_date": "2025-01-02", "equity": 100.0},
            {"trade_date": "2025-01-03", "equity": 110.0},
            {"trade_date": "2025-01-06", "equity": 105.0},
        ],
    )

    with pytest.raises(ValueError, match="initial_cash"):
        analyze_backtest_robustness(result, rolling_window=2)
