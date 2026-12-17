import math

import pytest

from ashare.backtest.commission import FeeSchedule


def test_buy_and_sell_fees_apply_stamp_duty_only_to_sell():
    fees = FeeSchedule(
        commission_rate=0.0003,
        min_commission=5.0,
        stamp_duty_rate=0.0005,
        transfer_fee_rate=0.00001,
    )

    buy = fees.calculate("buy", 100_000)
    sell = fees.calculate("sell", 100_000)

    assert buy["commission"] == pytest.approx(30.0)
    assert buy["stamp_duty"] == pytest.approx(0.0)
    assert buy["transfer_fee"] == pytest.approx(1.0)
    assert buy["total"] == pytest.approx(31.0)
    assert sell["commission"] == pytest.approx(30.0)
    assert sell["stamp_duty"] == pytest.approx(50.0)
    assert sell["transfer_fee"] == pytest.approx(1.0)
    assert sell["total"] == pytest.approx(81.0)


@pytest.mark.parametrize("amount", [-1, math.nan, math.inf, -math.inf])
def test_fee_calculation_rejects_negative_or_non_finite_amount(amount):
    with pytest.raises(ValueError, match="成交金额"):
        FeeSchedule().calculate("buy", amount)


@pytest.mark.parametrize("side", ["", "BUY", "hold", None])
def test_fee_calculation_rejects_unknown_side(side):
    with pytest.raises(ValueError, match="成交方向"):
        FeeSchedule().calculate(side, 1000)


@pytest.mark.parametrize("field,value", [
    ("commission_rate", -0.1),
    ("min_commission", math.nan),
    ("stamp_duty_rate", math.inf),
    ("transfer_fee_rate", -0.01),
])
def test_fee_schedule_rejects_invalid_rates(field, value):
    with pytest.raises(ValueError):
        FeeSchedule(**{field: value})
