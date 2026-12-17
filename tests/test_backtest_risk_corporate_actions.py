from types import SimpleNamespace

import pytest

from ashare.backtest.risk_manager import RiskManager, RiskPolicy


def test_bonus_share_adjustment_rescales_trailing_high_watermark():
    manager = RiskManager(RiskPolicy(
        stop_loss_pct=None,
        trailing_stop_pct=0.10,
    ))
    position = SimpleNamespace(average_cost=10.0)
    manager.evaluate_close({"sh600000": position}, {"sh600000": 12.0}, None)

    # A 1-for-1 bonus issue halves the comparable per-share price.
    manager.adjust_price_scale("sh600000", 0.5)
    position.average_cost = 5.0
    exits = manager.evaluate_close(
        {"sh600000": position}, {"sh600000": 6.1}, None
    )

    assert manager.high_watermarks["sh600000"] == pytest.approx(6.0)
    assert exits == {}


def test_split_adjustment_does_not_create_false_trailing_stop():
    manager = RiskManager(RiskPolicy(
        stop_loss_pct=None,
        trailing_stop_pct=0.12,
    ))
    position = SimpleNamespace(average_cost=20.0)
    manager.evaluate_close({"sh600000": position}, {"sh600000": 24.0}, None)

    # A 2-for-1 split halves the comparable price and cost basis.
    manager.adjust_price_scale("sh600000", 0.5)
    position.average_cost = 10.0
    exits = manager.evaluate_close(
        {"sh600000": position}, {"sh600000": 12.2}, None
    )

    assert manager.high_watermarks["sh600000"] == pytest.approx(12.0)
    assert exits == {}


@pytest.mark.parametrize("scale", [0, -1, float("inf"), float("nan")])
def test_price_scale_rejects_invalid_values(scale):
    manager = RiskManager(RiskPolicy())
    with pytest.raises(ValueError):
        manager.adjust_price_scale("sh600000", scale)
