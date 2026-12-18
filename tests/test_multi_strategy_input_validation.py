import pytest

from ashare.backtest.multi_strategy import (
    StrategySpec,
    MultiStrategyConfig,
    StrategySleeveLedger,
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


def test_strategy_names_are_canonicalized_and_duplicate_names_rejected():
    assert StrategySpec(" alpha ").name == "alpha"
    with pytest.raises(ValueError, match="不能重复"):
        MultiStrategyConfig([StrategySpec("alpha"), StrategySpec(" alpha ")])


def test_extreme_weights_are_safe_for_initial_sleeve_cash_allocation():
    from ashare.backtest.multi_strategy import _normalized_positive_weights

    weights = _normalized_positive_weights([1e308, 1e308])
    assert weights == pytest.approx([0.5, 0.5])
    ledger = StrategySleeveLedger(
        1000.0, {"alpha": weights[0], "beta": weights[1]}
    )
    assert ledger.cash_snapshot() == pytest.approx({"alpha": 500.0, "beta": 500.0})


@pytest.mark.parametrize("quantity", [True, -1, 2**63])
def test_capped_lot_allocation_rejects_quantity_outside_int64(quantity):
    from ashare.backtest.multi_strategy import allocate_capped_lots

    with pytest.raises(ValueError, match="quantity 必须是 int64"):
        allocate_capped_lots(quantity, {"alpha": 1}, {"alpha": 100})


@pytest.mark.parametrize("capacity", [True, -1, 2**63])
def test_capped_lot_allocation_rejects_capacity_outside_int64(capacity):
    from ashare.backtest.multi_strategy import allocate_capped_lots

    with pytest.raises(ValueError, match="capacity 必须是 int64"):
        allocate_capped_lots(100, {"alpha": 1}, {"alpha": capacity})


def test_capped_lot_allocation_rejects_lot_size_outside_int64():
    from ashare.backtest.multi_strategy import allocate_capped_lots

    with pytest.raises(ValueError, match="lot_size 必须是 int64"):
        allocate_capped_lots(100, {"alpha": 1}, {"alpha": 100}, lot_size=2**63)
