from datetime import date
from types import SimpleNamespace

import pytest

from ashare.backtest.risk_manager import RiskManager, RiskPolicy


@pytest.mark.parametrize(
    "value",
    [True, float("nan"), float("inf"), float("-inf"), 0, 1, "invalid"],
)
def test_risk_policy_rejects_non_finite_or_invalid_thresholds(value):
    with pytest.raises(ValueError):
        RiskPolicy(stop_loss_pct=value)


def test_risk_manager_rejects_non_finite_close_and_cost_without_mutating_watermark():
    manager = RiskManager(RiskPolicy(trailing_stop_pct=0.1))
    position = SimpleNamespace(average_cost=10.0)

    for price in (float("nan"), float("inf"), 0):
        with pytest.raises(ValueError, match="有限正数"):
            manager.evaluate_close(
                {"A": position}, {"A": price}, date(2026, 1, 5)
            )
    assert manager.high_watermarks == {}


@pytest.mark.parametrize("holding_sessions", [True, -1, 1.5, "2"])
def test_risk_manager_rejects_invalid_holding_session_counts(holding_sessions):
    manager = RiskManager(RiskPolicy(max_holding_days=5))
    with pytest.raises(ValueError, match="非负整数"):
        manager.evaluate_close(
            {"A": SimpleNamespace(average_cost=10.0)},
            {"A": 10.0},
            date(2026, 1, 5),
            {"A": holding_sessions},
        )


def test_risk_manager_updates_watermark_and_triggers_close_based_exit():
    manager = RiskManager(RiskPolicy(trailing_stop_pct=0.1))
    position = SimpleNamespace(average_cost=10.0)

    assert manager.evaluate_close(
        {"A": position}, {"A": 12.0}, date(2026, 1, 5)
    ) == {}
    assert manager.high_watermarks == {"A": 12.0}

    exits = manager.evaluate_close(
        {"A": position}, {"A": 10.7}, date(2026, 1, 6)
    )
    assert exits == {"A": "trailing_stop"}
    assert manager.high_watermarks == {"A": 12.0}


def test_risk_manager_rejects_boolean_price_scale():
    manager = RiskManager(RiskPolicy(trailing_stop_pct=0.1))
    manager.high_watermarks["A"] = 12.0

    with pytest.raises(ValueError, match="缩放比例"):
        manager.adjust_price_scale("A", True)

    assert manager.high_watermarks == {"A": 12.0}
