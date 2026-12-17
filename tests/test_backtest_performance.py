import math

import pytest

from ashare.backtest.performance import calculate_performance


def test_performance_includes_initial_cash_in_drawdown_and_first_session_return():
    result = calculate_performance(
        [
            {"trade_date": "2025-01-02", "equity": 900.0},
            {"trade_date": "2025-01-03", "equity": 990.0},
        ],
        [],
        1000.0,
    )

    assert result["total_return"] == pytest.approx(-0.01)
    assert result["max_drawdown"] == pytest.approx(-0.10)
    assert result["annualized_return"] == pytest.approx(0.99 ** 126 - 1)
    assert result["sharpe_ratio"] == pytest.approx(0.0)


def test_single_session_annualization_uses_initial_cash_to_close_return():
    result = calculate_performance(
        [{"trade_date": "2025-01-02", "equity": 900.0}],
        [],
        1000.0,
    )

    assert result["annualized_return"] == pytest.approx(0.9 ** 252 - 1)
    assert result["max_drawdown"] == pytest.approx(-0.1)
    assert result["sharpe_ratio"] is None


@pytest.mark.parametrize("initial_cash", [0, -1, math.nan, math.inf])
def test_performance_rejects_invalid_initial_cash(initial_cash):
    with pytest.raises(ValueError, match="初始资金"):
        calculate_performance(
            [{"trade_date": "2025-01-02", "equity": 1000.0}],
            [],
            initial_cash,
        )
