from types import SimpleNamespace

import pytest

from ashare.backtest.models import BacktestError
from ashare.backtest.engine import (
    _execute_order_transactionally,
    _publish_staged_account_state,
    _assert_multi_strategy_cash_reconciliation,
    _cancel_pending_orders_for_share_ratio_change,
    _unresolved_rights_before_share_ratio_change,
    _unresolved_bonus_before_share_ratio_change,
)


def test_paired_account_mutation_publishes_both_ledgers_after_success():
    portfolio = SimpleNamespace(cash=100.0, positions={"sh600000": 100})
    sleeves = SimpleNamespace(cash_by_strategy={"alpha": 100.0})

    result = _publish_staged_account_state(
        portfolio,
        sleeves,
        lambda staged: (
            setattr(staged, "cash", staged.cash - 25.0) or 25.0
        ),
        lambda ledger, amount, staged: ledger.cash_by_strategy.__setitem__(
            "alpha", ledger.cash_by_strategy["alpha"] - amount
        ),
    )

    assert result == 25.0
    assert portfolio.cash == 75.0
    assert portfolio.positions == {"sh600000": 100}
    assert sleeves.cash_by_strategy == {"alpha": 75.0}


def test_paired_account_mutation_discards_both_staged_states_on_failure():
    portfolio = SimpleNamespace(cash=100.0, positions={"sh600000": 100})
    sleeves = SimpleNamespace(cash_by_strategy={"alpha": 100.0})

    def fail_after_staged_ledger_mutation(ledger, amount, staged):
        ledger.cash_by_strategy["alpha"] -= amount
        raise ValueError("sleeve allocation failed")

    with pytest.raises(ValueError, match="sleeve allocation failed"):
        _publish_staged_account_state(
            portfolio,
            sleeves,
            lambda staged: (
                setattr(staged, "cash", staged.cash - 25.0) or 25.0
            ),
            fail_after_staged_ledger_mutation,
        )

    assert portfolio.cash == 100.0
    assert portfolio.positions == {"sh600000": 100}
    assert sleeves.cash_by_strategy == {"alpha": 100.0}


def test_paired_account_mutation_requires_sleeve_operation_when_ledger_exists():
    portfolio = SimpleNamespace(cash=100.0)
    sleeves = SimpleNamespace(cash_by_strategy={"alpha": 100.0})

    with pytest.raises(BacktestError, match="缺少对应的袖套账本更新"):
        _publish_staged_account_state(
            portfolio, sleeves, lambda staged: setattr(staged, "cash", 50.0)
        )
    assert portfolio.cash == 100.0
    assert sleeves.cash_by_strategy == {"alpha": 100.0}



class _FakeSleeveLedger:
    def __init__(self, *, fail=False):
        self.registered = []
        self.fail = fail

    def register_buy_fill(self, code, quantity, cost, allocations, trade_date):
        self.registered.append((code, quantity, cost, allocations, trade_date))
        if self.fail:
            raise ValueError("sleeve fill allocation failed")

    def register_sell_fill(self, code, quantity, proceeds, trade_date, **kwargs):
        self.registered.append((code, quantity, proceeds, trade_date, kwargs))
        if self.fail:
            raise ValueError("sleeve sell allocation failed")


def _execution_broker():
    from datetime import date
    from ashare.backtest.broker import SimulatedBroker
    from ashare.backtest.models import BacktestConfig
    from ashare.backtest.portfolio import Portfolio

    config = BacktestConfig(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        strategy_name="atomic-fill",
        initial_cash=100_000.0,
        slippage_rate=0.0,
        max_participation_rate=1.0,
        min_commission=0.0,
        transfer_fee_rate=0.0,
    )
    portfolio = Portfolio(config.initial_cash)
    broker = SimulatedBroker(config, portfolio, {})
    order = broker.submit_market_order(
        "sh600000", "buy", date(2026, 1, 5), date(2026, 1, 6), 100
    )
    order.strategy_allocations = {"alpha": 100.0}
    bar = {
        "open": 10.0, "high": 10.0, "low": 10.0,
        "volume": 100_000, "_no_price_limit": True,
    }
    return broker, order, bar


def test_broker_fill_and_sleeve_failure_roll_back_physical_account():
    from datetime import date
    broker, order, bar = _execution_broker()
    ledger = _FakeSleeveLedger(fail=True)
    before_cash = broker.portfolio.cash

    with pytest.raises(ValueError, match="sleeve fill allocation failed"):
        _execute_order_transactionally(
            broker, order, bar, date(2026, 1, 6), ledger, None
        )

    assert broker.portfolio.cash == before_cash
    assert broker.portfolio.positions == {}
    assert order.filled_quantity == 0
    assert broker.fills == []
    assert ledger.registered == []


def test_broker_fill_and_sleeve_allocation_commit_together():
    from datetime import date
    broker, order, bar = _execution_broker()
    ledger = _FakeSleeveLedger()

    fill = _execute_order_transactionally(
        broker, order, bar, date(2026, 1, 6), ledger, None
    )

    assert fill is not None
    assert order.filled_quantity == 100
    assert broker.fills == [fill]
    assert broker.portfolio.positions["sh600000"].quantity == 100
    assert len(ledger.registered) == 1
    assert ledger.registered[0][1] == 100



def _execution_sell_broker():
    from datetime import date
    from ashare.backtest.broker import SimulatedBroker
    from ashare.backtest.models import BacktestConfig, Position
    from ashare.backtest.portfolio import Portfolio

    config = BacktestConfig(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        strategy_name="atomic-sell",
        initial_cash=10_000.0,
        slippage_rate=0.0,
        max_participation_rate=1.0,
        min_commission=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
    )
    portfolio = Portfolio(config.initial_cash)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
        buy_date=date(2026, 1, 5),
    )
    broker = SimulatedBroker(config, portfolio, {})
    order = broker.submit_market_order(
        "sh600000", "sell", date(2026, 1, 5), date(2026, 1, 6), 100
    )
    bar = {
        "open": 11.0, "high": 11.0, "low": 11.0,
        "volume": 100_000, "_no_price_limit": True,
    }
    return broker, order, bar


def test_sell_fill_and_sleeve_failure_roll_back_physical_account():
    from datetime import date
    broker, order, bar = _execution_sell_broker()
    ledger = _FakeSleeveLedger(fail=True)
    before = broker.portfolio.export_state()

    with pytest.raises(ValueError, match="sleeve sell allocation failed"):
        _execute_order_transactionally(
            broker, order, bar, date(2026, 1, 6), ledger, 1_000.0
        )

    assert broker.portfolio.export_state() == before
    assert order.filled_quantity == 0
    assert broker.fills == []
    assert ledger.registered == []


def test_sell_fill_and_sleeve_allocation_commit_together():
    from datetime import date
    broker, order, bar = _execution_sell_broker()
    ledger = _FakeSleeveLedger()

    fill = _execute_order_transactionally(
        broker, order, bar, date(2026, 1, 6), ledger, 1_000.0
    )

    assert fill is not None
    assert order.status == "filled"
    assert order.filled_quantity == 100
    assert broker.portfolio.positions == {}
    assert len(broker.portfolio.realized_trades) == 1
    assert len(broker.fills) == 1
    assert len(ledger.registered) == 1


def test_fill_updates_canonical_order_when_caller_passes_detached_identity():
    from datetime import date
    from types import SimpleNamespace

    broker, canonical_order, bar = _execution_broker()
    detached_order = SimpleNamespace(order_id=canonical_order.order_id)

    fill = _execute_order_transactionally(
        broker, detached_order, bar, date(2026, 1, 6), None, None
    )

    assert fill is not None
    assert canonical_order.status == "filled"
    assert canonical_order.filled_quantity == 100
    assert detached_order is not canonical_order
    assert not hasattr(detached_order, "filled_quantity")


def test_paired_account_and_risk_mutation_roll_back_together():
    portfolio = SimpleNamespace(cash=100.0)
    sleeves = SimpleNamespace(cash_by_strategy={"alpha": 100.0})
    risk = SimpleNamespace(high_watermarks={"sh600000": 12.0})

    def fail_risk_update(staged_risk, amount, staged_portfolio):
        staged_risk.high_watermarks["sh600000"] = 6.0
        raise ValueError("risk watermark overflow")

    with pytest.raises(ValueError, match="risk watermark overflow"):
        _publish_staged_account_state(
            portfolio,
            sleeves,
            lambda staged: setattr(staged, "cash", 50.0) or 50.0,
            lambda ledger, amount, staged: ledger.cash_by_strategy.__setitem__(
                "alpha", 50.0
            ),
            risk_manager=risk,
            risk_action=fail_risk_update,
        )

    assert portfolio.cash == 100.0
    assert sleeves.cash_by_strategy == {"alpha": 100.0}
    assert risk.high_watermarks == {"sh600000": 12.0}


def test_paired_account_and_risk_mutation_publish_together():
    portfolio = SimpleNamespace(cash=100.0)
    sleeves = SimpleNamespace(cash_by_strategy={"alpha": 100.0})
    risk = SimpleNamespace(high_watermarks={"sh600000": 12.0})

    _publish_staged_account_state(
        portfolio,
        sleeves,
        lambda staged: setattr(staged, "cash", 50.0) or 50.0,
        lambda ledger, amount, staged: ledger.cash_by_strategy.__setitem__(
            "alpha", 50.0
        ),
        risk_manager=risk,
        risk_action=lambda staged_risk, amount, staged: (
            staged_risk.high_watermarks.__setitem__("sh600000", 6.0)
        ),
    )

    assert portfolio.cash == 50.0
    assert sleeves.cash_by_strategy == {"alpha": 50.0}
    assert risk.high_watermarks == {"sh600000": 6.0}



def test_transaction_refreshes_sleeve_cash_after_partial_buy_fill():
    from datetime import date
    from ashare.backtest.multi_strategy import StrategySleeveLedger

    broker, order, bar = _execution_broker()
    broker.portfolio.cash = 9_000.0
    order.quantity = 1_000
    order.strategy_allocations = {"alpha": 0.5, "beta": 0.5}
    ledger = StrategySleeveLedger(
        9_000.0, {"alpha": 0.5, "beta": 0.5}
    )

    first = _execute_order_transactionally(
        broker, order, bar, date(2026, 1, 6), ledger, None
    )
    second = _execute_order_transactionally(
        broker, order, bar, date(2026, 1, 6), ledger, None
    )

    assert first is not None
    assert first.quantity == 800
    assert second is None
    assert order.status == "partially_filled"
    assert ledger.cash_by_strategy["alpha"] >= 0
    assert ledger.cash_by_strategy["beta"] >= 0
    assert sum(ledger.cash_by_strategy.values()) == pytest.approx(
        broker.portfolio.cash
    )



def test_daily_sleeve_cash_reconciliation_rejects_negative_strategy_cash():
    portfolio = SimpleNamespace(cash=100.0)
    sleeves = SimpleNamespace(
        cash_by_strategy={"alpha": -1.0, "beta": 101.0}
    )

    with pytest.raises(BacktestError, match="虚拟现金为负数"):
        _assert_multi_strategy_cash_reconciliation(
            portfolio, sleeves, "2026-01-06"
        )


def test_daily_sleeve_cash_reconciliation_rejects_non_finite_cash():
    portfolio = SimpleNamespace(cash=100.0)
    sleeves = SimpleNamespace(
        cash_by_strategy={"alpha": float("nan"), "beta": 100.0}
    )

    with pytest.raises(BacktestError, match="非有限值"):
        _assert_multi_strategy_cash_reconciliation(
            portfolio, sleeves, "2026-01-06"
        )



def test_split_cancels_pending_orders_for_affected_security_only():
    from types import SimpleNamespace

    partial = SimpleNamespace(
        code="sh600000", side="sell", quantity=100, filled_quantity=40,
        remaining_quantity=60, status="partially_filled", reject_reason=None,
    )
    pending_buy = SimpleNamespace(
        code="sh600000", side="buy", quantity=200, filled_quantity=0,
        remaining_quantity=200, status="pending", reject_reason=None,
    )
    unrelated = SimpleNamespace(
        code="sz000001", side="buy", quantity=100, filled_quantity=0,
        remaining_quantity=100, status="pending", reject_reason=None,
    )
    pending = [partial, pending_buy, unrelated]

    cancelled = _cancel_pending_orders_for_share_ratio_change(
        pending, "sh600000"
    )

    assert cancelled == 2
    assert pending == [unrelated]
    assert partial.status == "cancelled"
    assert partial.filled_quantity == 40
    assert partial.quantity == 100
    assert "拆并股" in partial.reject_reason
    assert pending_buy.status == "cancelled"
    assert unrelated.status == "pending"


def test_split_rejects_uncredited_rights_entitlement_with_pre_split_quantity_basis():
    import pandas as pd

    actions = pd.DataFrame([{
        "code": "sh600000", "rights_ratio": 0.3,
        "rights_subscribe": True,
        "rights_credit_date": pd.Timestamp("2026-01-20"),
        "event_id": "rights-2026-01",
    }])
    entitlements = {0: {"rights_paid": True, "rights_credited": False}}

    unresolved = _unresolved_rights_before_share_ratio_change(
        actions, entitlements, "sh600000", pd.Timestamp("2026-01-15").date()
    )

    assert unresolved == ["rights-2026-01"]


def test_split_allows_rights_entitlement_already_credited():
    import pandas as pd

    actions = pd.DataFrame([{
        "code": "sh600000", "rights_ratio": 0.3,
        "rights_subscribe": True,
        "rights_credit_date": pd.Timestamp("2026-01-10"),
        "event_id": "rights-2026-01",
    }])
    entitlements = {0: {"rights_credited": True}}

    unresolved = _unresolved_rights_before_share_ratio_change(
        actions, entitlements, "sh600000", pd.Timestamp("2026-01-15").date()
    )

    assert unresolved == []


def test_split_rejects_same_day_rights_credit_until_credit_is_processed():
    import pandas as pd

    actions = pd.DataFrame([{
        "code": "sh600000", "rights_ratio": 0.3,
        "rights_subscribe": True,
        "rights_credit_date": pd.Timestamp("2026-01-15"),
        "event_id": "rights-same-day",
    }])
    pending = {0: {"rights_paid": True, "rights_credited": False}}
    credited = {0: {"rights_paid": True, "rights_credited": True}}
    split_date = pd.Timestamp("2026-01-15").date()

    assert _unresolved_rights_before_share_ratio_change(
        actions, pending, "sh600000", split_date
    ) == ["rights-same-day"]
    assert _unresolved_rights_before_share_ratio_change(
        actions, credited, "sh600000", split_date
    ) == []


def test_split_rejects_same_day_bonus_credit_until_credit_is_processed():
    import pandas as pd

    actions = pd.DataFrame([{
        "code": "sh600000", "share_ratio": 0.5,
        "share_credit_date": pd.Timestamp("2026-01-15"),
        "event_id": "bonus-same-day",
    }])
    pending = {0: {"shares_credited": False}}
    credited = {0: {"shares_credited": True}}
    split_date = pd.Timestamp("2026-01-15").date()

    assert _unresolved_bonus_before_share_ratio_change(
        actions, pending, "sh600000", split_date
    ) == ["bonus-same-day"]
    assert _unresolved_bonus_before_share_ratio_change(
        actions, credited, "sh600000", split_date
    ) == []
