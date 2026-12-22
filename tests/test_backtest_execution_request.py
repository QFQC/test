from datetime import date

import pytest

from ashare.web import BacktestExecutionRequest


def test_backtest_request_preserves_benchmark_adjustment_and_cost_configuration():
    request = BacktestExecutionRequest(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
        codes=["sh600000"],
        benchmark_code="sh000300",
        signal_adjust_type="hfq",
        execution_adjust_type="none",
        commission_rate=0.00025,
        min_commission=6,
        stamp_duty_rate=0.0005,
        slippage_rate=0.0015,
    )

    config = request.to_backtest_config()

    assert config.benchmark_code == "sh000300"
    assert config.signal_adjust_type == "hfq"
    assert config.execution_adjust_type == "none"
    assert config.commission_rate == 0.00025
    assert config.min_commission == 6
    assert config.stamp_duty_rate == 0.0005
    assert config.slippage_rate == 0.0015


def test_backtest_request_rejects_malformed_benchmark_code():
    request = BacktestExecutionRequest(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
        codes=["sh600000"],
        benchmark_code="000300",
    )

    with pytest.raises(ValueError, match="benchmark_code"):
        request.to_backtest_config()
