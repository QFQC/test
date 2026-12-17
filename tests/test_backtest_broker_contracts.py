from datetime import date

import pytest

from ashare.backtest.broker import SimulatedBroker
from ashare.backtest.models import BacktestConfig
from ashare.backtest.portfolio import Portfolio


def _broker():
    config = BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        strategy_name="test",
    )
    portfolio = Portfolio(100_000)
    return SimulatedBroker(config, portfolio, {})


@pytest.mark.parametrize("quantity", [0, -100, 1.5, 100.9, "100", True])
def test_market_order_rejects_non_positive_or_non_integer_quantities(quantity):
    broker = _broker()
    with pytest.raises(ValueError, match="正整数"):
        broker.submit_market_order(
            "sh600000", "buy", date(2025, 1, 1),
            date(2025, 1, 2), quantity,
        )
    assert broker.orders == []


def test_market_order_requires_execution_after_signal_date():
    broker = _broker()
    with pytest.raises(ValueError, match="晚于信号日期"):
        broker.submit_market_order(
            "sh600000", "buy", date(2025, 1, 2),
            date(2025, 1, 2), 100,
        )


def test_broker_refuses_fill_before_scheduled_execution_date():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1),
        date(2025, 1, 3), 100,
    )

    with pytest.raises(ValueError, match="计划执行日期"):
        broker.execute_order(
            order,
            {"open": 10.0, "high": 10.0, "low": 10.0, "volume": 10_000},
            date(2025, 1, 2),
        )

    assert order.attempt_count == 0
    assert broker.fills == []

@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("volume", float("inf")),
        ("volume", float("nan")),
        ("open", float("inf")),
        ("high", float("nan")),
        ("low", float("-inf")),
        ("upper_limit", float("nan")),
        ("lower_limit", float("inf")),
    ],
)
def test_broker_rejects_non_finite_execution_bar_values(field, value):
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1),
        date(2025, 1, 2), 100,
    )
    bar = {
        "open": 10.0,
        "high": 10.5,
        "low": 9.5,
        "volume": 100_000,
        "upper_limit": 11.0,
        "lower_limit": 9.0,
        "_no_price_limit": True,
    }
    bar[field] = value

    fill = broker.execute_order(order, bar, date(2025, 1, 2))

    assert fill is None
    assert order.status == "rejected"
    assert "有限" in order.reject_reason or "NaN" in order.reject_reason
    assert broker.fills == []

