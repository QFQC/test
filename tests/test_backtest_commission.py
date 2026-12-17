import math

import pytest

from datetime import date

import pandas as pd

from ashare.backtest.commission import (
    FeeSchedule, load_historical_fee_schedules, resolve_historical_fee_schedule,
)
from ashare.backtest.models import BacktestError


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



def _historical_fee_row(**overrides):
    row = {
        "effective_from": "2020-01-01",
        "effective_to": "2025-12-31",
        "source": "broker-contract-test-fixture",
        "commission_rate": 0.0003,
        "min_commission": 5.0,
        "stamp_duty_rate": 0.0005,
        "transfer_fee_rate": 0.00001,
    }
    row.update(overrides)
    return row


def test_historical_fee_schedule_loads_effective_dated_rates(tmp_path):
    path = tmp_path / "fees.csv"
    pd.DataFrame([
        _historical_fee_row(effective_to="2023-08-27", stamp_duty_rate=0.001),
        _historical_fee_row(
            effective_from="2023-08-28", stamp_duty_rate=0.0005
        ),
    ]).to_csv(path, index=False)

    schedules = load_historical_fee_schedules(
        path, date(2023, 1, 1), date(2024, 12, 31)
    )
    before = resolve_historical_fee_schedule(date(2023, 8, 27), schedules)
    after = resolve_historical_fee_schedule(date(2023, 8, 28), schedules)

    assert before.stamp_duty_rate == pytest.approx(0.001)
    assert after.stamp_duty_rate == pytest.approx(0.0005)


def test_historical_fee_schedule_rejects_overlapping_periods(tmp_path):
    path = tmp_path / "fees.csv"
    pd.DataFrame([
        _historical_fee_row(effective_to="2024-06-30"),
        _historical_fee_row(effective_from="2024-06-30"),
    ]).to_csv(path, index=False)

    with pytest.raises(BacktestError, match="有效期存在重叠"):
        load_historical_fee_schedules(
            path, date(2024, 1, 1), date(2024, 12, 31)
        )


def test_historical_fee_schedule_gaps_fail_closed(tmp_path):
    path = tmp_path / "fees.csv"
    pd.DataFrame([
        _historical_fee_row(effective_to="2024-06-30"),
        _historical_fee_row(effective_from="2024-07-02"),
    ]).to_csv(path, index=False)

    schedules = load_historical_fee_schedules(
        path, date(2024, 1, 1), date(2024, 12, 31)
    )
    with pytest.raises(BacktestError, match="未唯一覆盖成交日期"):
        resolve_historical_fee_schedule(date(2024, 7, 1), schedules)
