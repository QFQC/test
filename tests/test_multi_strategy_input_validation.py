import pytest

from ashare.backtest.multi_strategy import (
    StrategySpec,
    allocate_strategy_budgets,
)


def test_strategy_spec_rejects_boolean_and_string_weights():
    for value in (True, "1.0"):
        with pytest.raises(ValueError, match="有限正数"):
            StrategySpec("momentum", weight=value)


def test_strategy_spec_rejects_non_string_stock_pool_codes():
    with pytest.raises(ValueError, match="只能包含字符串"):
        StrategySpec("momentum", stock_pool=("sh.600000", 600001))


def test_strategy_spec_rejects_string_as_stock_pool_container():
    with pytest.raises(ValueError, match="代码序列"):
        StrategySpec("momentum", stock_pool="sh.600000")


@pytest.mark.parametrize(
    ("equity", "cash"),
    [
        (True, 100.0),
        (100.0, False),
        ("100", 100.0),
        (100.0, "100"),
    ],
)
def test_strategy_budget_rejects_boolean_or_string_cash_inputs(equity, cash):
    with pytest.raises(ValueError, match="有限非负数值"):
        allocate_strategy_budgets(
            equity, cash,
            [StrategySpec("a"), StrategySpec("b")],
        )


def test_strategy_budget_respects_equity_and_cash_cap():
    result = allocate_strategy_budgets(
        1000.0, 600.0,
        [StrategySpec("a", weight=1), StrategySpec("b", weight=3)],
    )
    assert [item.budget for item in result] == pytest.approx([150.0, 450.0])
    assert sum(item.budget for item in result) == pytest.approx(600.0)


def test_strategy_budget_normalizes_extreme_finite_weights_without_overflow():
    result = allocate_strategy_budgets(
        1000.0, 800.0,
        [StrategySpec("a", weight=1e308), StrategySpec("b", weight=1e308)],
    )
    assert [item.budget for item in result] == pytest.approx([400.0, 400.0])
    assert sum(item.weight for item in result) == pytest.approx(1.0)
