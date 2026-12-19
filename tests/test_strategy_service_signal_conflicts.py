from datetime import date

import pandas as pd
import pytest

from ashare.strategies import strategy_service
from ashare.strategies.strategy_context import StrategyContext
from ashare.strategies.strategy_models import StrategyResult, StrategySignal


class _StaticStrategy:
    def __init__(self, signals):
        self._signals = signals

    def run(self, context):
        return StrategyResult(
            strategy_name="static",
            signal_date=context.signal_date,
            execute_date=context.execute_date,
            signals=list(self._signals),
        )


@pytest.mark.parametrize("actions", [("buy", "buy"), ("buy", "sell"), ("sell", "buy")])
def test_run_strategy_rejects_multiple_signals_for_same_security(monkeypatch, actions):
    day = date(2026, 12, 18)
    execute_day = date(2026, 12, 21)
    signals = [
        StrategySignal("sh600000", day, actions[0], execute_date=execute_day),
        StrategySignal("sh600000", day, actions[1], execute_date=execute_day),
    ]
    monkeypatch.setattr(
        strategy_service.strategy_registry,
        "create",
        lambda name, **params: _StaticStrategy(signals),
    )
    context = StrategyContext(signal_date=day, execute_date=execute_day, market_data=pd.DataFrame({"code": [], "trade_date": []}))

    with pytest.raises(ValueError, match="多个信号"):
        strategy_service.run_strategy(
            "static", context, apply_risk_filter=False,
        )


def test_run_strategy_accepts_one_signal_per_security(monkeypatch):
    day = date(2026, 12, 18)
    execute_day = date(2026, 12, 21)
    signals = [
        StrategySignal("sh600000", day, "buy", execute_date=execute_day),
        StrategySignal("sz000001", day, "sell", execute_date=execute_day),
    ]
    monkeypatch.setattr(
        strategy_service.strategy_registry,
        "create",
        lambda name, **params: _StaticStrategy(signals),
    )
    context = StrategyContext(signal_date=day, execute_date=execute_day, market_data=pd.DataFrame({"code": [], "trade_date": []}))

    result = strategy_service.run_strategy(
        "static", context, apply_risk_filter=False,
    )

    assert [(item.code, item.action) for item in result.signals] == [
        ("sh600000", "buy"), ("sz000001", "sell"),
    ]
