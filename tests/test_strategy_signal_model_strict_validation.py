import pytest
from datetime import date, datetime

from ashare.strategies.strategy_models import StrategySignal


@pytest.mark.parametrize("score", [True, "1.5", float("nan"), float("inf")])
def test_strategy_signal_rejects_non_real_score(score):
    with pytest.raises(ValueError):
        StrategySignal("sh600000", date(2025, 1, 1), "buy", score=score)


@pytest.mark.parametrize("target", [True, "0.5", float("nan"), 1.1])
def test_strategy_signal_rejects_invalid_target_weight(target):
    with pytest.raises(ValueError):
        StrategySignal("sh600000", date(2025, 1, 1), "buy", target_weight=target)


@pytest.mark.parametrize("signal_date", [datetime(2025, 1, 1), "2025-01-01"])
def test_strategy_signal_requires_pure_signal_date(signal_date):
    with pytest.raises(ValueError):
        StrategySignal("sh600000", signal_date, "buy")


@pytest.mark.parametrize("execute_date", [datetime(2025, 1, 2), "2025-01-02"])
def test_strategy_signal_requires_pure_execute_date(execute_date):
    with pytest.raises(ValueError):
        StrategySignal("sh600000", date(2025, 1, 1), "buy", execute_date=execute_date)


def test_strategy_signal_accepts_optional_execute_date_and_numeric_values():
    signal = StrategySignal("sh600000", date(2025, 1, 1), "buy", score=1, target_weight=0.5)
    assert signal.execute_date is None
    assert signal.score == 1.0
    assert signal.target_weight == 0.5
