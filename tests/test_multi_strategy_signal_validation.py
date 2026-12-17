from datetime import date, datetime
from types import SimpleNamespace

import pytest

from ashare.backtest.models import BacktestError
from ashare.backtest.multi_strategy import StrategySpec, resolve_signal_conflicts


def _signal(**overrides):
    values = {
        "code": "sh600000",
        "action": "buy",
        "signal_date": date(2025, 1, 1),
        "execute_date": date(2025, 1, 2),
        "target_weight": 0.5,
        "reason": "test",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _strategies():
    return [StrategySpec("alpha", 1), StrategySpec("beta", 1)]


@pytest.mark.parametrize("overrides", [
    {"code": None}, {"code": 600000}, {"code": " "},
    {"action": None}, {"action": 1}, {"action": "hold"},
    {"signal_date": datetime(2025, 1, 1)},
    {"execute_date": datetime(2025, 1, 2)},
    {"execute_date": date(2024, 12, 31)},
    {"target_weight": True}, {"target_weight": "0.5"},
    {"target_weight": float("nan")}, {"target_weight": 1.1},
    {"reason": None},
])
def test_signal_conflict_resolution_rejects_invalid_signal_fields(overrides):
    with pytest.raises(BacktestError):
        resolve_signal_conflicts(
            {"alpha": [_signal(**overrides)]}, _strategies()
        )


def test_signal_conflict_resolution_rejects_duplicate_strategy_names():
    with pytest.raises(BacktestError, match="不能重复"):
        resolve_signal_conflicts(
            {}, [StrategySpec("alpha"), StrategySpec("alpha")]
        )


def test_signal_conflict_resolution_rejects_non_strategy_specs():
    with pytest.raises(BacktestError, match="StrategySpec"):
        resolve_signal_conflicts({}, [object()])


def test_signal_conflict_resolution_rejects_unknown_or_non_string_strategy_key():
    for key in ("missing", 1):
        with pytest.raises(BacktestError, match="未配置策略"):
            resolve_signal_conflicts({key: [_signal()]}, _strategies())


def test_signal_conflict_resolution_rejects_string_signal_container():
    with pytest.raises(BacktestError, match="信号对象序列"):
        resolve_signal_conflicts({"alpha": "not-signals"}, _strategies())


def test_signal_conflict_resolution_keeps_valid_weighted_buy_signal():
    result = resolve_signal_conflicts(
        {"alpha": [_signal()], "beta": []}, _strategies()
    )
    assert len(result) == 1
    assert result[0].action == "buy"
    assert result[0].target_weight == pytest.approx(0.5)
    assert result[0].strategy_allocations == {"alpha": 1.0}


def test_signal_conflicts_normalize_extreme_weights_without_overflow():
    strategies = [StrategySpec("alpha", 1e308), StrategySpec("beta", 1e308)]
    result = resolve_signal_conflicts(
        {"alpha": [_signal(target_weight=0.2)],
         "beta": [_signal(target_weight=0.8)]},
        strategies,
        conflict_policy="weighted_vote",
    )
    assert len(result) == 1
    assert result[0].action == "buy"
    assert result[0].strategy_allocations == {
        "alpha": pytest.approx(0.5), "beta": pytest.approx(0.5)
    }
    assert result[0].target_weight == pytest.approx(0.5)
