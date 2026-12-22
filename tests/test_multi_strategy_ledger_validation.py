from datetime import date, datetime

import pytest

from ashare.backtest.models import BacktestError
from ashare.backtest.multi_strategy import (
    StrategySleeveLedger, _SleevePosition, _normalize_entitlement_quantities,
)


def _ledger():
    ledger = StrategySleeveLedger(1000, {"alpha": 1})
    return ledger


@pytest.mark.parametrize("value", [True, "1", float("nan"), float("inf"), -1])
def test_ledger_rejects_invalid_initial_cash(value):
    with pytest.raises(ValueError):
        StrategySleeveLedger(value, {"alpha": 1})


@pytest.mark.parametrize("allocations", [{"alpha": True}, {"alpha": "1"}, {1: 1}, {" ": 1}])
def test_ledger_rejects_invalid_allocations(allocations):
    with pytest.raises(ValueError):
        StrategySleeveLedger._normalize_allocations(allocations)


@pytest.mark.parametrize("code", [None, 600000, " "])
def test_buy_fill_rejects_invalid_security_code_without_mutation(code):
    ledger = _ledger()
    before = ledger.export_state()
    with pytest.raises(ValueError):
        ledger.register_buy_fill(code, 100, 1000, {"alpha": 1}, date(2025, 1, 2))
    assert ledger.export_state() == before


@pytest.mark.parametrize("trade_date", [datetime(2025, 1, 2), "2025-01-02"])
def test_buy_fill_requires_pure_date_without_mutation(trade_date):
    ledger = _ledger()
    before = ledger.export_state()
    with pytest.raises(ValueError):
        ledger.register_buy_fill("sh600000", 100, 1000, {"alpha": 1}, trade_date)
    assert ledger.export_state() == before


@pytest.mark.parametrize("value", [True, "1000", float("nan"), float("inf")])
def test_buy_fill_rejects_non_real_cost(value):
    ledger = _ledger()
    with pytest.raises(ValueError):
        ledger.register_buy_fill("sh600000", 100, value, {"alpha": 1}, date(2025, 1, 2))
    assert ledger.snapshot() == []


def test_sell_fill_rejects_invalid_date_before_changing_cost_basis():
    ledger = _ledger()
    ledger.register_buy_fill("sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2))
    ledger.roll_trade_day()
    before = ledger.export_state()
    with pytest.raises(ValueError):
        ledger.register_sell_fill("sh600000", 100, 1100, datetime(2025, 1, 3))
    assert ledger.export_state() == before


def test_receivable_rejects_non_string_event_id_and_preserves_state():
    ledger = _ledger()
    with pytest.raises(ValueError):
        ledger.register_cash_receivable(1, 10, {"alpha": 100}, date(2025, 1, 5))
    assert ledger.dividend_receivables_by_event == {}


def test_receivable_rejects_invalid_entitlement_mapping():
    ledger = _ledger()
    with pytest.raises(ValueError):
        ledger.register_cash_receivable("event-1", 10, {"alpha": True}, date(2025, 1, 5))
    assert ledger.dividend_receivables_by_event == {}


def test_restore_rejects_string_numeric_cash_without_mutating_existing_ledger():
    ledger = _ledger()
    before = ledger.export_state()
    state = before | {"cash_by_strategy": {"alpha": "1000"}}
    with pytest.raises(BacktestError):
        ledger.restore_state(state)
    assert ledger.export_state() == before


def test_restore_rejects_non_string_position_identity_without_mutation():
    ledger = _ledger()
    before = ledger.export_state()
    state = before | {
        "cash_by_strategy": {"alpha": 1000.0},
        "positions": [{
            "code": 600000, "strategy_name": "alpha", "quantity": 100,
            "sellable_quantity": 0, "cost_basis": 1000.0,
        }],
    }
    with pytest.raises(BacktestError):
        ledger.restore_state(state)
    assert ledger.export_state() == before


def test_restore_rejects_boolean_schema_version_without_mutation():
    ledger = _ledger()
    before = ledger.export_state()
    with pytest.raises(BacktestError):
        ledger.restore_state(before | {"schema_version": True})
    assert ledger.export_state() == before


def test_restore_rejects_non_string_strategy_cash_key_without_mutation():
    ledger = _ledger()
    before = ledger.export_state()
    with pytest.raises(BacktestError):
        ledger.restore_state(before | {"cash_by_strategy": {1: 1000.0}})
    assert ledger.export_state() == before


def test_allocation_rejects_duplicate_names_after_normalization():
    with pytest.raises(ValueError, match="重复"):
        StrategySleeveLedger._normalize_allocations({"alpha": 0, " alpha ": 1})


def test_entitlement_quantities_reject_duplicate_normalized_strategy_names():
    ledger = _ledger()
    with pytest.raises(ValueError, match="重复"):
        ledger.register_cash_receivable(
            "event-1", 10, {"alpha": 50, " alpha ": 50}, date(2025, 1, 5)
        )
    assert ledger.dividend_receivables_by_event == {}


def test_share_exchange_rejects_negative_target_quantity_without_source_position():
    ledger = _ledger()
    before = ledger.export_state()
    with pytest.raises(ValueError):
        ledger.apply_share_exchange(
            "sh600000", "sh600001", 1.0, -1, 0.0, date(2025, 1, 2)
        )
    assert ledger.export_state() == before


def test_share_exchange_rejects_sellable_quantity_without_source_position():
    ledger = _ledger()
    before = ledger.export_state()
    with pytest.raises(ValueError):
        ledger.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 0, 0.0, date(2025, 1, 2),
            target_sellable_quantity=1,
        )
    assert ledger.export_state() == before



def test_share_ratio_validates_all_sleeves_before_mutating_any():
    ledger = StrategySleeveLedger(3000, {"alpha": 1, "beta": 1})
    ledger.register_buy_fill(
        "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
    )
    ledger.register_buy_fill(
        "sh600000", 100, 1000, {"beta": 1}, date(2025, 1, 2)
    )
    ledger.roll_trade_day()
    # Force the second sleeve to have a fractional entitlement under 1/3.
    ledger._positions["sh600000"]["beta"].quantity = 101
    ledger._positions["sh600000"]["beta"].sellable_quantity = 101
    before = ledger.export_state()
    with pytest.raises(BacktestError, match="零碎股"):
        ledger.apply_share_ratio("sh600000", 1 / 3)
    assert ledger.export_state() == before


def test_share_ratio_preserves_total_cost_and_converts_sellable_quantity():
    ledger = StrategySleeveLedger(4000, {"alpha": 1})
    ledger.register_buy_fill(
        "sh600000", 300, 3000, {"alpha": 1}, date(2025, 1, 2)
    )
    ledger.roll_trade_day()
    before_cost = sum(
        pos.cost_basis for pos in ledger._positions["sh600000"].values()
    )
    ledger.apply_share_ratio("sh600000", 2)
    position = ledger._positions["sh600000"]["alpha"]
    assert position.quantity == 600
    assert position.sellable_quantity == 600
    assert position.cost_basis == pytest.approx(before_cost)



def test_entitlement_quantity_rejects_duplicate_normalized_name_after_zero_value():
    with pytest.raises(ValueError, match="规范化后重复"):
        _normalize_entitlement_quantities({"alpha": 0, " alpha ": 10})


def test_ledger_normalizes_extreme_finite_weights_without_overflow():
    normalized = StrategySleeveLedger._normalize_allocations(
        {"alpha": 1e308, "beta": 1e308}
    )
    assert normalized == {"alpha": pytest.approx(0.5), "beta": pytest.approx(0.5)}


def test_sell_fill_failure_rolls_back_all_sleeve_state(monkeypatch):
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
    )
    ledger.roll_trade_day()
    before = ledger.export_state()

    def fail_after_mutation(staged, *args, **kwargs):
        staged.cash_by_strategy["alpha"] = -999999.0
        staged.realized.append({"strategy_name": "corrupt"})
        raise RuntimeError("injected sell ledger failure")

    monkeypatch.setattr(
        StrategySleeveLedger, "_register_sell_fill_inplace",
        fail_after_mutation,
    )
    with pytest.raises(RuntimeError, match="injected"):
        ledger.register_sell_fill(
            "sh600000", 100, 1100, date(2025, 1, 3),
            total_cost_basis=1000,
        )
    assert ledger.export_state() == before


def test_buy_fill_failure_rolls_back_all_sleeve_state(monkeypatch):
    ledger = _ledger()
    before = ledger.export_state()

    def fail_after_mutation(staged, *args, **kwargs):
        staged.cash_by_strategy["alpha"] = -999999.0
        staged._positions["sh600000"] = {
            "alpha": _SleevePosition(quantity=100, cost_basis=1000.0)
        }
        raise RuntimeError("injected buy ledger failure")

    monkeypatch.setattr(
        StrategySleeveLedger, "_register_buy_fill_inplace",
        fail_after_mutation,
    )
    with pytest.raises(RuntimeError, match="injected"):
        ledger.register_buy_fill(
            "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
        )
    assert ledger.export_state() == before



def test_share_exchange_failure_rolls_back_all_sleeve_state(monkeypatch):
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
    )
    before = ledger.export_state()

    def fail_after_mutation(staged, *args, **kwargs):
        staged._positions.pop("sh600000", None)
        staged.cash_by_strategy["alpha"] = -999999.0
        raise RuntimeError("injected share exchange failure")

    monkeypatch.setattr(
        StrategySleeveLedger, "_apply_share_exchange_inplace",
        fail_after_mutation,
    )
    with pytest.raises(RuntimeError, match="injected"):
        ledger.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 100, 0.0, date(2025, 1, 3)
        )
    assert ledger.export_state() == before


def test_share_exchange_rejects_target_quantity_that_cash_settles_whole_shares():
    ledger = StrategySleeveLedger(3000, {"alpha": 1})
    ledger.register_buy_fill(
        "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
    )
    before = ledger.export_state()

    # A 1:1 exchange of 100 shares must deliver 100 whole target shares.
    # Reporting only 99 and compensating the missing whole share in cash is
    # not a fractional-share settlement and must fail without mutation.
    with pytest.raises(BacktestError, match="整数股权益不一致"):
        ledger.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 99, 10.0, date(2025, 1, 3)
        )

    assert ledger.export_state() == before


def test_share_exchange_caps_sellable_allocation_to_sleeve_target_quantity():
    ledger = StrategySleeveLedger(1000, {"alpha": 1, "beta": 1})
    ledger.register_buy_fill(
        "sh600000", 100, 100.0, {"alpha": 1}, date(2025, 1, 2)
    )
    ledger.register_buy_fill(
        "sh600000", 1, 1.0, {"beta": 1}, date(2025, 1, 2)
    )
    ledger.roll_trade_day()
    # Both sleeves have one sellable source share. Under a 1:2 exchange,
    # largest-remainder whole-share allocation gives alpha 50 target shares
    # and beta none; beta's half-share is settled in cash.
    ledger._positions["sh600000"]["alpha"].sellable_quantity = 1
    ledger._positions["sh600000"]["beta"].sellable_quantity = 1

    ledger.apply_share_exchange(
        "sh600000", "sh600001", 0.5, 50, 5.0, date(2025, 1, 3),
        target_sellable_quantity=1,
    )

    target = ledger._positions["sh600001"]
    assert target["alpha"].quantity == 50
    assert target["alpha"].sellable_quantity == 1
    assert "beta" not in target
    assert sum(pos.quantity for pos in target.values()) == 50
    assert sum(pos.sellable_quantity for pos in target.values()) == 1
    cash_events = [
        row for row in ledger.realized
        if row["event_type"] == "share_exchange_fractional_cash"
    ]
    assert [(row["strategy_name"], row["quantity"]) for row in cash_events] == [
        ("beta", pytest.approx(0.5))
    ]


def test_share_exchange_fractional_cash_residue_is_scoped_to_current_event():
    ledger = StrategySleeveLedger(3000, {"alpha": 1, "beta": 1})
    ledger.register_buy_fill(
        "sh600000", 103, 1030, {"alpha": 1, "beta": 1}, date(2025, 1, 2)
    )
    ledger.apply_share_exchange(
        "sh600000", "sh600001", 0.5, 51, 2.0, date(2025, 1, 3)
    )
    first_cash = {
        row["strategy_name"]: row["net_proceeds"]
        for row in ledger.realized
        if row["event_type"] == "share_exchange_fractional_cash"
    }
    assert sum(first_cash.values()) == pytest.approx(2.0)

    ledger.register_buy_fill(
        "sh600000", 103, 1030, {"alpha": 1, "beta": 1}, date(2025, 1, 3)
    )
    realized_start = len(ledger.realized)
    ledger.apply_share_exchange(
        "sh600000", "sh600001", 0.5, 51, 2.0, date(2025, 1, 3)
    )
    second_rows = [
        row for row in ledger.realized[realized_start:]
        if row["event_type"] == "share_exchange_fractional_cash"
    ]
    assert sum(row["net_proceeds"] for row in second_rows) == pytest.approx(2.0)
    assert all(row["net_proceeds"] >= 0 for row in second_rows)



def test_rights_payment_failure_rolls_back_sleeve_cash(monkeypatch):
    ledger = _ledger()
    before = ledger.export_state()

    def fail_after_mutation(staged, *args, **kwargs):
        staged.cash_by_strategy["alpha"] = -500.0
        raise RuntimeError("injected rights payment failure")

    monkeypatch.setattr(
        StrategySleeveLedger, "_register_rights_payment_inplace",
        fail_after_mutation,
    )
    with pytest.raises(RuntimeError, match="injected"):
        ledger.register_rights_payment(100, {"alpha": 10})
    assert ledger.export_state() == before


def test_rights_payment_and_credit_cost_follow_whole_share_allocation():
    ledger = StrategySleeveLedger(1000.0, {"alpha": 1.0, "beta": 1.0})
    ledger.cash_by_strategy["alpha"] = 100.0
    ledger.cash_by_strategy["beta"] = 100.0

    # Three record-date shares split 1:2 produce one whole rights share.
    # Largest remainder assigns that share to beta; alpha receives no whole
    # share and therefore must not bear subscription cost.
    ledger.register_rights_payment(
        30.0, {"alpha": 1, "beta": 2}, share_quantity=1,
    )
    assert ledger.cash_by_strategy["alpha"] == pytest.approx(100.0)
    assert ledger.cash_by_strategy["beta"] == pytest.approx(70.0)

    ledger.apply_rights_credit(
        "sh600000", 1, 30.0, {"alpha": 1, "beta": 2},
    )
    book = ledger._positions["sh600000"]
    assert "alpha" not in book
    assert book["beta"].quantity == 1
    assert book["beta"].cost_basis == pytest.approx(30.0)
    assert sum(pos.cost_basis for pos in book.values()) == pytest.approx(30.0)


def test_rights_credit_failure_rolls_back_positions(monkeypatch):
    ledger = _ledger()
    before = ledger.export_state()

    def fail_after_mutation(staged, *args, **kwargs):
        staged._positions["sh600000"] = {
            "alpha": _SleevePosition(quantity=100, cost_basis=1000.0)
        }
        raise RuntimeError("injected rights credit failure")

    monkeypatch.setattr(
        StrategySleeveLedger, "_apply_rights_credit_inplace",
        fail_after_mutation,
    )
    with pytest.raises(RuntimeError, match="injected"):
        ledger.apply_rights_credit("sh600000", 100, 1000, {"alpha": 10})
    assert ledger.export_state() == before


def test_dividend_settlement_failure_preserves_receivable(monkeypatch):
    ledger = _ledger()
    ledger.register_cash_receivable(
        "dividend-1", 100, {"alpha": 10}, date(2025, 1, 5)
    )
    before = ledger.export_state()

    def fail_after_mutation(staged, *args, **kwargs):
        staged.dividend_receivables_by_event.pop("dividend-1")
        staged.dividend_receivable_pay_dates.pop("dividend-1")
        staged.cash_by_strategy["alpha"] += 100
        raise RuntimeError("injected dividend settlement failure")

    monkeypatch.setattr(
        StrategySleeveLedger, "_settle_cash_receivable_inplace",
        fail_after_mutation,
    )
    with pytest.raises(RuntimeError, match="injected"):
        ledger.settle_cash_receivable("dividend-1", date(2025, 1, 5))
    assert ledger.export_state() == before



def test_cash_income_failure_rolls_back_cash_and_realized_records(monkeypatch):
    ledger = _ledger()
    before = ledger.export_state()

    def fail_after_mutation(staged, *args, **kwargs):
        staged.cash_by_strategy["alpha"] = 999999.0
        staged.realized.append({"event_type": "corrupt"})
        raise RuntimeError("injected cash income failure")

    monkeypatch.setattr(
        StrategySleeveLedger, "_register_cash_income_inplace",
        fail_after_mutation,
    )
    with pytest.raises(RuntimeError, match="injected"):
        ledger.register_cash_income(
            "sh600000", 100, {"alpha": 10}, date(2025, 1, 3)
        )
    assert ledger.export_state() == before


def test_position_reconciliation_failure_rolls_back_all_sleeves(monkeypatch):
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
    )
    before = ledger.export_state()

    def fail_after_mutation(staged, *args, **kwargs):
        staged._positions["sh600000"]["alpha"].quantity = 1
        raise RuntimeError("injected reconciliation failure")

    monkeypatch.setattr(
        StrategySleeveLedger, "_reconcile_position_inplace",
        fail_after_mutation,
    )
    with pytest.raises(RuntimeError, match="injected"):
        ledger.reconcile_position(
            "sh600000", 100, 1000, date(2025, 1, 3)
        )
    assert ledger.export_state() == before



def test_share_exchange_honors_reported_target_total_and_allocates_aggregate_fraction():
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 101, 1000, {"alpha": 1}, date(2025, 1, 2)
    )
    ledger.apply_share_exchange(
        "sh600000", "sh600001", 1.5, 151, 100.0, date(2025, 1, 3)
    )
    target = ledger._positions["sh600001"]["alpha"]
    assert target.quantity == 151
    assert target.cost_basis == pytest.approx(1000 - 1000 * 0.5 / 151.5)
    fractional_rows = [
        row for row in ledger.realized
        if row["event_type"] == "share_exchange_fractional_cash"
    ]
    assert len(fractional_rows) == 1
    assert fractional_rows[0]["quantity"] == pytest.approx(0.5)
    assert fractional_rows[0]["net_proceeds"] == pytest.approx(100.0)



def test_forced_cash_settlement_failure_preserves_original_sellable_quantities():
    from datetime import date
    from ashare.backtest.multi_strategy import StrategySleeveLedger

    ledger = StrategySleeveLedger(1_000.0, {"alpha": 1.0})
    ledger.register_buy_fill(
        "sh600000", 100, 1_000.0, {"alpha": 1.0}, date(2026, 1, 5)
    )
    before_positions = ledger.snapshot()
    before_cash = ledger.cash_snapshot()

    with pytest.raises(BacktestError, match="策略虚拟成本与组合成本不平"):
        ledger.register_forced_cash_settlement(
            "sh600000", 100, 1_000.0, date(2026, 1, 6),
            total_cost_basis=900.0,
        )

    assert ledger.snapshot() == before_positions
    assert ledger.cash_snapshot() == before_cash



def test_rights_payment_rejects_insufficient_entitled_sleeve_cash_atomically():
    from ashare.backtest.models import BacktestError

    ledger = StrategySleeveLedger(
        200.0, {"alpha": 0.9, "beta": 0.1}
    )
    # Equal entitled share counts debit 100 from each sleeve; alpha has
    # enough cash while beta deliberately does not.
    ledger.cash_by_strategy["alpha"] = 150.0
    ledger.cash_by_strategy["beta"] = 50.0
    before = ledger.cash_snapshot()

    with pytest.raises(BacktestError, match="策略 beta 配股缴款资金不足"):
        ledger.register_rights_payment(200.0, {"alpha": 1, "beta": 1})

    assert ledger.cash_snapshot() == before



@pytest.mark.parametrize(
    "operation",
    ["buy", "sell", "rights_payment", "rights_credit", "receivable", "cash_income"],
)
def test_ledger_rejects_unknown_strategy_account_without_mutation(operation):
    ledger = _ledger()
    if operation == "sell":
        ledger.register_buy_fill(
            "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
        )
        ledger.roll_trade_day()
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="未配置的策略虚拟账户"):
        if operation == "buy":
            ledger.register_buy_fill(
                "sh600000", 100, 1000, {"ghost": 1}, date(2025, 1, 2)
            )
        elif operation == "sell":
            ledger.register_sell_fill(
                "sh600000", 100, 1100, date(2025, 1, 3),
                strategy_names=("ghost",), total_cost_basis=1000,
            )
        elif operation == "rights_payment":
            ledger.register_rights_payment(10, {"ghost": 100})
        elif operation == "rights_credit":
            ledger.apply_rights_credit(
                "sh600000", 100, 1000, {"ghost": 100}
            )
        elif operation == "receivable":
            ledger.register_cash_receivable(
                "event-ghost", 10, {"ghost": 100}, date(2025, 1, 5)
            )
        else:
            ledger.register_cash_income(
                "sh600000", 10, {"ghost": 100}, date(2025, 1, 3)
            )

    assert ledger.export_state() == before



def test_buy_fill_rejects_insufficient_strategy_cash_without_mutation():
    ledger = _ledger()
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="策略 alpha 买入成交资金不足"):
        ledger.register_buy_fill(
            "sh600000", 100, 1000.01, {"alpha": 1}, date(2025, 1, 2)
        )

    assert ledger.export_state() == before



def test_cash_income_reversal_cannot_overdraw_strategy_cash():
    ledger = _ledger()
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="现金收入冲正资金不足"):
        ledger.register_cash_income(
            "sh600000", -1000.01, {"alpha": 100}, date(2025, 1, 3)
        )

    assert ledger.export_state() == before



def test_partial_sell_uses_pre_fill_quantity_for_pooled_cost_allocation():
    ledger = StrategySleeveLedger(4000.0, {"alpha": 1.0, "beta": 1.0})
    ledger.register_buy_fill(
        "sh600000", 200, 2000.0, {"alpha": 1, "beta": 1},
        date(2026, 1, 5),
    )
    ledger.roll_trade_day()

    records = ledger.register_sell_fill(
        "sh600000", 100, 1100.0, date(2026, 1, 6),
        total_cost_basis=2000.0,
    )

    # A 100-share partial sale from a 200-share pooled position removes
    # exactly half of the physical cost basis, regardless of sleeve order.
    assert sum(row["cost_basis"] for row in records) == pytest.approx(1000.0)
    assert sum(row["realized_pnl"] for row in records) == pytest.approx(100.0)
    assert sum(row["cost_basis"] for row in ledger.snapshot()) == pytest.approx(1000.0)
    assert {row["quantity"] for row in ledger.snapshot()} == {50}


def test_forced_cash_settlement_closes_t_plus_one_locked_sleeves_atomically():
    ledger = StrategySleeveLedger(2000.0, {"alpha": 1.0, "beta": 1.0})
    assigned = ledger.register_buy_fill(
        "sh600000", 100, 1000.0, {"alpha": 1, "beta": 1},
        date(2026, 1, 5),
    )
    assert assigned == {"alpha": 50, "beta": 50}
    assert ledger.sellable_quantity("sh600000") == 0

    records = ledger.register_forced_cash_settlement(
        "sh600000", 100, 900.0, date(2026, 1, 6),
        total_cost_basis=1000.0,
    )

    assert ledger.snapshot() == []
    assert ledger.cash_snapshot() == {
        "alpha": pytest.approx(950.0),
        "beta": pytest.approx(950.0),
    }
    assert sum(row["net_proceeds"] for row in records) == pytest.approx(900.0)
    assert sum(row["cost_basis"] for row in records) == pytest.approx(1000.0)
    assert sum(row["realized_pnl"] for row in records) == pytest.approx(-100.0)



@pytest.mark.parametrize("cash", [-0.01, -1000.0, float("-inf")])
def test_restore_rejects_negative_strategy_cash_without_mutating_ledger(cash):
    ledger = _ledger()
    before = ledger.export_state()
    state = before | {"cash_by_strategy": {"alpha": cash}}

    with pytest.raises(BacktestError, match="现金不能为负数|数值字段无效"):
        ledger.restore_state(state)

    assert ledger.export_state() == before


def test_restore_normalizes_tiny_negative_rounding_residue_to_zero():
    ledger = _ledger()
    state = ledger.export_state() | {"cash_by_strategy": {"alpha": -1e-9}}

    ledger.restore_state(state)

    assert ledger.cash_by_strategy["alpha"] == 0.0



def test_restore_rejects_realized_attribution_for_unknown_strategy():
    ledger = _ledger()
    before = ledger.export_state()
    state = before | {
        "realized": [{
            "strategy_name": "ghost",
            "trade_date": "2025-01-03",
            "quantity": 100,
            "cost_basis": 1000.0,
            "net_proceeds": 1100.0,
            "realized_pnl": 100.0,
        }],
    }

    with pytest.raises(BacktestError, match="未知策略"):
        ledger.restore_state(state)

    assert ledger.export_state() == before


@pytest.mark.parametrize("quantity", [True, 1.5, -1])
def test_restore_rejects_invalid_realized_fill_quantities(quantity):
    ledger = _ledger()
    before = ledger.export_state()
    state = before | {
        "realized": [{
            "strategy_name": "alpha",
            "trade_date": "2025-01-03",
            "quantity": quantity,
            "cost_basis": 1000.0,
            "net_proceeds": 1100.0,
            "realized_pnl": 100.0,
        }],
    }

    with pytest.raises(BacktestError, match="成交归因数量无效"):
        ledger.restore_state(state)

    assert ledger.export_state() == before


def test_restore_rejects_invalid_realized_fill_date():
    ledger = _ledger()
    before = ledger.export_state()
    state = before | {
        "realized": [{
            "code": "sh600000",
            "strategy_name": "alpha",
            "trade_date": "2025-01-03garbage",
            "quantity": 100,
            "cost_basis": 1000.0,
            "net_proceeds": 1100.0,
            "realized_pnl": 100.0,
        }],
    }

    with pytest.raises(BacktestError, match="成交归因日期无效"):
        ledger.restore_state(state)

    assert ledger.export_state() == before



def test_restore_accepts_cash_dividend_attributed_to_record_date_shares():
    ledger = _ledger()
    state = ledger.export_state() | {
        "realized": [{
            "code": "sh600000",
            "strategy_name": "alpha",
            "trade_date": "2025-01-05",
            "quantity": 100,
            "cost_basis": 0.0,
            "net_proceeds": 10.0,
            "realized_pnl": 10.0,
            "event_type": "cash_dividend",
        }],
    }

    ledger.restore_state(state)

    assert ledger.realized[0]["event_type"] == "cash_dividend"
    assert ledger.realized[0]["quantity"] == 100


@pytest.mark.parametrize("ratio", [1e-12, 1e308])
def test_share_ratio_rejects_underflow_or_overflow_without_mutation(ratio):
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
    )
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="归零|有限数值范围"):
        ledger.apply_share_ratio("sh600000", ratio)

    assert ledger.export_state() == before


@pytest.mark.parametrize(
    "changes",
    [
        {"realized_pnl": 99.0},
        {"cost_basis": 900.0},
        {"event_type": "unknown_event"},
        {"code": ""},
    ],
)
def test_restore_rejects_inconsistent_realized_attribution_without_mutation(changes):
    ledger = _ledger()
    before = ledger.export_state()
    row = {
        "code": "sh600000",
        "strategy_name": "alpha",
        "trade_date": "2025-01-03",
        "quantity": 100,
        "cost_basis": 1000.0,
        "net_proceeds": 1100.0,
        "realized_pnl": 100.0,
    }
    row.update(changes)
    state = before | {"realized": [row]}

    with pytest.raises(BacktestError, match="损益与净收入/成本不一致|事件类型无效|证券代码无效"):
        ledger.restore_state(state)

    assert ledger.export_state() == before


def test_restore_accepts_empty_code_for_cash_dividend_receivable_settlement():
    ledger = _ledger()
    state = ledger.export_state() | {
        "realized": [{
            "code": "",
            "strategy_name": "alpha",
            "trade_date": "2025-01-05",
            "quantity": 0,
            "cost_basis": 0.0,
            "net_proceeds": 10.0,
            "realized_pnl": 10.0,
            "event_type": "cash_dividend",
        }],
    }

    ledger.restore_state(state)

    assert ledger.realized[0]["event_type"] == "cash_dividend"


def test_restore_round_trips_fractional_share_exchange_cash_event():
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 3, 30.0, {"alpha": 1}, date(2025, 1, 2)
    )
    ledger.apply_share_exchange(
        "sh600000", "sh600001", 0.5, 1, 12.0, date(2025, 1, 3)
    )

    state = ledger.export_state()
    restored = _ledger()
    restored.restore_state(state)

    assert restored.export_state() == state
    event = restored.realized[0]
    assert event["event_type"] == "share_exchange_fractional_cash"
    assert event["quantity"] == pytest.approx(0.5)
    assert event["target_code"] == "sh600001"


@pytest.mark.parametrize("field", ["quantity", "sellable_quantity"])
def test_restore_rejects_position_quantities_above_signed_64_bit_range(field):
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000.0, {"alpha": 1}, date(2025, 1, 2)
    )
    state = ledger.export_state()
    state["positions"][0][field] = 2**63

    restored = _ledger()
    before = restored.export_state()
    with pytest.raises(BacktestError, match="持仓数量/成本无效"):
        restored.restore_state(state)
    assert restored.export_state() == before


@pytest.mark.parametrize("quantity", [2**63, True])
def test_strategy_ledger_rejects_buy_fill_quantity_outside_int64(quantity):
    ledger = _ledger()
    before = ledger.export_state()
    with pytest.raises(ValueError, match="成交数量"):
        ledger.register_buy_fill(
            "sh600000", quantity, 1.0, {"alpha": 1}, date(2025, 1, 2)
        )
    assert ledger.export_state() == before


def test_strategy_ledger_rejects_buy_that_overflows_existing_sleeve_quantity():
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000.0, {"alpha": 1}, date(2025, 1, 2)
    )
    position = ledger._positions["sh600000"]["alpha"]
    position.quantity = 2**63 - 1
    position.sellable_quantity = 2**63 - 1
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="持仓数量超过 int64"):
        ledger.register_buy_fill(
            "sh600000", 1, 1.0, {"alpha": 1}, date(2025, 1, 3)
        )
    assert ledger.export_state() == before


def test_strategy_ledger_rejects_sell_fill_quantity_outside_int64():
    ledger = _ledger()
    with pytest.raises(ValueError, match="卖出数量"):
        ledger.register_sell_fill(
            "sh600000", 2**63, 0.0, date(2025, 1, 2)
        )


@pytest.mark.parametrize("entitlements", [
    {"alpha": 2**63},
    {"alpha": 2**63 - 1, "beta": 1},
])
def test_entitlement_quantities_reject_int64_overflow(entitlements):
    with pytest.raises(ValueError, match="int64"):
        _normalize_entitlement_quantities(entitlements)


def test_strategy_share_ratio_rejects_quantity_overflow_atomically():
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000.0, {"alpha": 1}, date(2025, 1, 2)
    )
    position = ledger._positions["sh600000"]["alpha"]
    position.quantity = 2**62
    position.sellable_quantity = 2**62
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="int64"):
        ledger.apply_share_ratio("sh600000", 2.0)

    assert ledger.export_state() == before


def test_strategy_rights_credit_rejects_quantity_overflow_atomically():
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000.0, {"alpha": 1}, date(2025, 1, 2)
    )
    position = ledger._positions["sh600000"]["alpha"]
    position.quantity = 2**63 - 1
    position.sellable_quantity = 2**63 - 1
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="int64"):
        ledger.apply_rights_credit(
            "sh600000", 1, 1.0, {"alpha": 1},
        )

    assert ledger.export_state() == before


def test_strategy_share_exchange_rejects_existing_target_quantity_overflow():
    ledger = _ledger()
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(quantity=1, sellable_quantity=1, cost_basis=1.0)
    }
    ledger._positions["sh600001"] = {
        "alpha": _SleevePosition(
            quantity=2**63 - 1, sellable_quantity=2**63 - 1, cost_basis=1.0
        )
    }
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="int64"):
        ledger.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 1, 0.0, date(2025, 1, 3),
        )

    assert ledger.export_state() == before


def test_strategy_share_exchange_rejects_cash_overflow_atomically():
    ledger = _ledger()
    ledger.cash_by_strategy["alpha"] = 1.7e308
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(quantity=1, sellable_quantity=1, cost_basis=1.0)
    }
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="溢出"):
        ledger.apply_share_exchange(
            "sh600000", "sh600001", 1.5, 1, 1e308, date(2025, 1, 3),
        )

    assert ledger.export_state() == before


@pytest.mark.parametrize("total_quantity,sellable_quantity", [
    (2**63, 0),
    (1, 2**63),
])
def test_reconcile_position_rejects_int64_quantity_overflow_atomically(
    total_quantity, sellable_quantity,
):
    ledger = _ledger()
    ledger.register_buy_fill(
        "sh600000", 100, 1000.0, {"alpha": 1}, date(2025, 1, 2)
    )
    before = ledger.export_state()

    with pytest.raises(ValueError, match="int64"):
        ledger.reconcile_position(
            "sh600000", total_quantity, 1000.0, date(2025, 1, 3),
            sellable_quantity=sellable_quantity,
        )

    assert ledger.export_state() == before


def test_reconcile_position_rejects_aggregate_existing_quantity_overflow_atomically():
    ledger = StrategySleeveLedger(1000.0, {"alpha": 1, "beta": 1})
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(2**63 - 1, 2**63 - 1, 500.0),
        "beta": _SleevePosition(1, 1, 500.0),
    }
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="合计持仓数量超过 int64"):
        ledger.reconcile_position(
            "sh600000", 100, 1000.0, date(2025, 1, 3),
        )

    assert ledger.export_state() == before



def test_strategy_sell_fill_rejects_cash_overflow_atomically():
    ledger = _ledger()
    ledger.cash_by_strategy["alpha"] = 1.7e308
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(quantity=100, sellable_quantity=100, cost_basis=1000.0)
    }
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="现金溢出"):
        ledger.register_sell_fill(
            "sh600000", 100, 1e308, date(2025, 1, 3),
            strategy_names=["alpha"], total_cost_basis=1000.0,
        )

    assert ledger.export_state() == before


def test_dividend_receivable_settlement_rejects_cash_overflow_atomically():
    ledger = _ledger()
    ledger.cash_by_strategy["alpha"] = 1.7e308
    ledger.register_cash_receivable(
        "dividend-overflow", 1e308, {"alpha": 1}, date(2025, 1, 3),
    )
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="现金溢出"):
        ledger.settle_cash_receivable(
            "dividend-overflow", date(2025, 1, 3),
        )

    assert ledger.export_state() == before


def test_cash_income_rejects_cash_overflow_atomically():
    ledger = _ledger()
    ledger.cash_by_strategy["alpha"] = 1.7e308
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="现金溢出"):
        ledger.register_cash_income(
            "sh600000", 1e308, {"alpha": 1}, date(2025, 1, 3),
        )

    assert ledger.export_state() == before



def test_strategy_roll_trade_day_rejects_invalid_later_sleeve_atomically():
    ledger = StrategySleeveLedger(2000.0, {"alpha": 1, "beta": 1})
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(quantity=100, sellable_quantity=0, cost_basis=500.0),
        "beta": _SleevePosition(quantity=2**63, sellable_quantity=0, cost_basis=500.0),
    }
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="T\+1 持仓数量/可卖数量无效"):
        ledger.roll_trade_day()

    assert ledger.export_state() == before


def test_strategy_roll_trade_day_releases_all_valid_sleeves():
    ledger = StrategySleeveLedger(2000.0, {"alpha": 1, "beta": 1})
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(quantity=100, sellable_quantity=0, cost_basis=500.0),
        "beta": _SleevePosition(quantity=200, sellable_quantity=100, cost_basis=500.0),
    }

    ledger.roll_trade_day()

    assert ledger._positions["sh600000"]["alpha"].sellable_quantity == 100
    assert ledger._positions["sh600000"]["beta"].sellable_quantity == 200



def test_strategy_roll_trade_day_rejects_aggregate_quantity_overflow_atomically():
    ledger = StrategySleeveLedger(2000.0, {"alpha": 1, "beta": 1})
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(quantity=2**63 - 1, sellable_quantity=0, cost_basis=500.0),
        "beta": _SleevePosition(quantity=1, sellable_quantity=0, cost_basis=500.0),
    }
    before = ledger.export_state()

    with pytest.raises(BacktestError, match="合计持仓数量超过 int64"):
        ledger.roll_trade_day()

    assert ledger.export_state() == before


@pytest.mark.parametrize("operation", ["receivable", "cash_income", "rights_payment"])
def test_strategy_pro_rata_cash_allocation_avoids_intermediate_overflow(operation):
    from math import isfinite

    initial_cash = 5e307 if operation == "cash_income" else 1.7e308
    ledger = StrategySleeveLedger(initial_cash, {"alpha": 1, "beta": 1})
    entitlements = {"alpha": 2**62 - 1, "beta": 2**62 - 1}

    if operation == "receivable":
        allocations = ledger.register_cash_receivable(
            "large-dividend", 1e308, entitlements, date(2025, 1, 5),
        )
        assert all(isfinite(value) for value in allocations.values())
        assert sum(allocations.values()) == pytest.approx(1e308)
    elif operation == "cash_income":
        ledger.register_cash_income(
            "sh600000", 1e308, entitlements, date(2025, 1, 5),
        )
        assert all(isfinite(value) for value in ledger.cash_by_strategy.values())
        assert sum(ledger.cash_by_strategy.values()) == pytest.approx(1.5e308)
    else:
        ledger.register_rights_payment(1e308, entitlements)
        assert all(isfinite(value) for value in ledger.cash_by_strategy.values())
        assert sum(ledger.cash_by_strategy.values()) == pytest.approx(7e307)


def test_equity_snapshot_rejects_market_value_overflow():
    ledger = _ledger()
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(
            quantity=2**63 - 1, sellable_quantity=2**63 - 1, cost_basis=1.0,
        )
    }

    with pytest.raises(BacktestError, match="市值溢出"):
        ledger.equity_snapshot(
            {"sh600000": 1e308}, date(2025, 1, 2),
        )


def test_equity_snapshot_rejects_dividend_receivable_aggregation_overflow():
    ledger = _ledger()
    ledger.dividend_receivables_by_event = {
        "event-1": {"alpha": 1e308},
        "event-2": {"alpha": 1e308},
    }

    with pytest.raises(BacktestError, match="股利应收无效或溢出"):
        ledger.equity_snapshot({}, date(2025, 1, 2))


def test_equity_snapshot_rejects_total_equity_overflow():
    ledger = _ledger()
    ledger.cash_by_strategy["alpha"] = 1e308
    ledger.dividend_receivables_by_event = {
        "event-1": {"alpha": 1e308},
    }

    with pytest.raises(BacktestError, match="总权益无效/溢出"):
        ledger.equity_snapshot({}, date(2025, 1, 2))



def test_reconcile_position_distributes_all_sellable_shares_by_largest_remainder():
    ledger = StrategySleeveLedger(1000, {"alpha": 1, "beta": 1})
    ledger._positions["sh600000"] = {
        "alpha": _SleevePosition(quantity=2, sellable_quantity=0, cost_basis=200.0),
        "beta": _SleevePosition(quantity=1, sellable_quantity=0, cost_basis=100.0),
    }

    ledger.reconcile_position(
        "sh600000", 3, 300.0, date(2025, 1, 3), sellable_quantity=2,
    )

    sleeves = ledger._positions["sh600000"]
    assert sum(position.quantity for position in sleeves.values()) == 3
    assert sum(position.sellable_quantity for position in sleeves.values()) == 2
    assert sleeves["alpha"].sellable_quantity == 1
    assert sleeves["beta"].sellable_quantity == 1


def test_dividend_receivable_settlement_returns_amount_credited_once():
    ledger = StrategySleeveLedger(1000.0, {"alpha": 1.0, "beta": 1.0})
    before_cash = sum(ledger.cash_by_strategy.values())
    allocations = ledger.register_cash_receivable(
        "dividend-1", 100.0, {"alpha": 1, "beta": 3}, date(2025, 1, 5),
    )

    settled = ledger.settle_cash_receivable(
        "dividend-1", date(2025, 1, 5),
    )

    assert sum(allocations.values()) == pytest.approx(100.0)
    assert settled == pytest.approx(100.0)
    assert sum(ledger.cash_by_strategy.values()) - before_cash == pytest.approx(100.0)
    assert sum(row["net_proceeds"] for row in ledger.realized) == pytest.approx(100.0)
    assert ledger.total_dividend_receivables() == 0.0


def test_settled_dividend_event_id_cannot_be_re_registered_after_checkpoint_restore():
    ledger = StrategySleeveLedger(1000.0, {"alpha": 1.0})
    ledger.register_cash_receivable(
        "dividend-once", 25.0, {"alpha": 10}, date(2025, 1, 5),
    )
    ledger.settle_cash_receivable("dividend-once", date(2025, 1, 5))

    checkpoint = ledger.export_state()
    restored = StrategySleeveLedger()
    restored.restore_state(checkpoint)

    assert restored.settled_dividend_events == {
        "dividend-once": date(2025, 1, 5),
    }
    with pytest.raises(BacktestError, match="已结算事件"):
        restored.register_cash_receivable(
            "dividend-once", 25.0, {"alpha": 10}, date(2025, 1, 5),
        )
    assert restored.cash_by_strategy["alpha"] == pytest.approx(1025.0)
    assert restored.export_state() == checkpoint


def test_restore_accepts_legacy_ledger_checkpoint_without_settled_dividend_events():
    ledger = StrategySleeveLedger(1000.0, {"alpha": 1.0})
    legacy = ledger.export_state()
    legacy.pop("settled_dividend_events")

    restored = StrategySleeveLedger()
    restored.restore_state(legacy)

    assert restored.settled_dividend_events == {}
    assert restored.export_state()["cash_by_strategy"] == legacy["cash_by_strategy"]


def test_positions_for_strategy_returns_only_owned_sleeve_positions():
    ledger = StrategySleeveLedger(2000, {"alpha": 1, "beta": 1})
    ledger.register_buy_fill(
        "sh600000", 100, 1000, {"alpha": 1}, date(2025, 1, 2)
    )
    ledger.register_buy_fill(
        "sh600001", 100, 1000, {"beta": 1}, date(2025, 1, 2)
    )
    assert ledger.positions_for_strategy("alpha") == [{
        "code": "sh600000", "quantity": 100, "sellable_quantity": 0,
    }]
    assert ledger.positions_for_strategy("beta") == [{
        "code": "sh600001", "quantity": 100, "sellable_quantity": 0,
    }]


def test_positions_for_strategy_rejects_unknown_sleeve():
    ledger = StrategySleeveLedger(1000, {"alpha": 1})
    with pytest.raises(BacktestError):
        ledger.positions_for_strategy("unknown")


def test_strategy_equity_summary_rejects_non_finite_snapshot_values():
    from ashare.backtest.multi_strategy import build_strategy_equity_summary

    with pytest.raises(BacktestError, match="无效或溢出"):
        build_strategy_equity_summary([
            {"strategy_name": "alpha", "trade_date": "2025-01-02",
             "equity": float("inf"), "cash": 100.0,
             "market_value": 0.0, "dividend_receivables": 0.0},
        ], {"alpha": 1000.0})


def test_strategy_equity_summary_rejects_invalid_initial_capital():
    from ashare.backtest.multi_strategy import build_strategy_equity_summary

    with pytest.raises(BacktestError, match="初始资金无效"):
        build_strategy_equity_summary([], {"alpha": float("nan")})


def test_strategy_equity_summary_rejects_missing_strategy_identity():
    from ashare.backtest.multi_strategy import build_strategy_equity_summary

    with pytest.raises(BacktestError, match="strategy_name"):
        build_strategy_equity_summary([
            {"strategy_name": "", "trade_date": "2025-01-02",
             "equity": 1000.0, "cash": 1000.0,
             "market_value": 0.0, "dividend_receivables": 0.0},
        ], {})
