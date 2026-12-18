from datetime import date

import pandas as pd
import pytest

from ashare.backtest.broker import SimulatedBroker
from ashare.backtest.models import BacktestConfig
from ashare.backtest.portfolio import Portfolio


def _broker():
    config = BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        strategy_name="test",
    )
    portfolio = Portfolio(100_000)
    return SimulatedBroker(config, portfolio, {})


@pytest.mark.parametrize("quantity", [0, -100, 1.5, 100.9, "100", True])
def test_market_order_rejects_non_positive_or_non_integer_quantities(quantity):
    broker = _broker()
    with pytest.raises(ValueError, match="正整数"):
        broker.submit_market_order(
            "sh600000", "buy", date(2025, 1, 1),
            date(2025, 1, 2), quantity,
        )
    assert broker.orders == []


def test_market_order_requires_execution_after_signal_date():
    broker = _broker()
    with pytest.raises(ValueError, match="晚于信号日期"):
        broker.submit_market_order(
            "sh600000", "buy", date(2025, 1, 2),
            date(2025, 1, 2), 100,
        )


def test_broker_refuses_fill_before_scheduled_execution_date():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1),
        date(2025, 1, 3), 100,
    )

    with pytest.raises(ValueError, match="计划执行日期"):
        broker.execute_order(
            order,
            {"open": 10.0, "high": 10.0, "low": 10.0, "volume": 10_000},
            date(2025, 1, 2),
        )

    assert order.attempt_count == 0
    assert broker.fills == []

@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("volume", float("inf")),
        ("volume", float("nan")),
        ("open", float("inf")),
        ("high", float("nan")),
        ("low", float("-inf")),
        ("upper_limit", float("nan")),
        ("lower_limit", float("inf")),
    ],
)
def test_broker_rejects_non_finite_execution_bar_values(field, value):
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1),
        date(2025, 1, 2), 100,
    )
    bar = {
        "open": 10.0,
        "high": 10.5,
        "low": 9.5,
        "volume": 100_000,
        "upper_limit": 11.0,
        "lower_limit": 9.0,
        "_no_price_limit": True,
    }
    bar[field] = value

    fill = broker.execute_order(order, bar, date(2025, 1, 2))

    assert fill is None
    assert order.status == "rejected"
    assert "有限" in order.reject_reason or "NaN" in order.reject_reason
    assert broker.fills == []




def test_partial_order_locks_historical_fee_schedule_at_first_successful_fill():
    config = BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        strategy_name="test",
        initial_cash=100_000,
        commission_rate=0.0003,
        min_commission=0,
        transfer_fee_rate=0,
        slippage_rate=0,
        max_participation_rate=0.1,
    )
    portfolio = Portfolio(config.initial_cash)
    schedules = pd.DataFrame([
        {
            "effective_from": pd.Timestamp("2025-01-01"),
            "effective_to": pd.Timestamp("2025-01-02"),
            "source": "historical_fee_schedule",
            "commission_rate": 0.001,
            "min_commission": 0.0,
            "stamp_duty_rate": 0.0005,
            "transfer_fee_rate": 0.0,
        },
        {
            "effective_from": pd.Timestamp("2025-01-03"),
            "effective_to": pd.Timestamp("2025-12-31"),
            "source": "historical_fee_schedule",
            "commission_rate": 0.002,
            "min_commission": 0.0,
            "stamp_duty_rate": 0.0005,
            "transfer_fee_rate": 0.0,
        },
    ])
    broker = SimulatedBroker(config, portfolio, {}, schedules)
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 2000
    )
    bar = {
        "open": 10.0, "high": 10.0, "low": 10.0,
        "volume": 10_000, "_no_price_limit": True,
    }

    first = broker.execute_order(order, bar, date(2025, 1, 2))
    second = broker.execute_order(order, bar, date(2025, 1, 3))

    assert first.quantity == 1000
    assert first.commission == pytest.approx(10.0)
    assert second.quantity == 1000
    assert second.commission == pytest.approx(10.0)
    assert order.fee_schedule["commission_rate"] == pytest.approx(0.001)
    assert order.fee_schedule_source == "historical_fee_schedule"

    restored = SimulatedBroker(config, Portfolio(config.initial_cash), {}, schedules)
    restored.restore_state(broker.export_state())
    assert restored.orders[0].fee_schedule["commission_rate"] == pytest.approx(0.001)
    assert restored.orders[0].fee_schedule_source == "historical_fee_schedule"


@pytest.mark.parametrize("field", ["gross_filled_amount", "commission_paid", "stamp_duty_paid", "transfer_fee_paid"])
def test_broker_snapshot_rejects_boolean_order_amounts(field):
    broker = _broker()
    broker.submit_market_order("sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100)
    state = broker.export_state()
    state["orders"][0][field] = True
    with pytest.raises(ValueError, match="数值字段无效"):
        _broker().restore_state(state)


def test_broker_snapshot_rejects_boolean_historical_fee_values():
    broker = _broker()
    order = broker.submit_market_order("sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100)
    order.fee_schedule = {"commission_rate": True, "min_commission": 0.0, "stamp_duty_rate": 0.0005, "transfer_fee_rate": 0.0}
    order.fee_schedule_source = "test"
    with pytest.raises(ValueError, match="数值字段无效"):
        _broker().restore_state(broker.export_state())



@pytest.mark.parametrize(
    ("filled", "status"),
    [
        (0, "partially_filled"),
        (100, "partially_filled"),
        (100, "filled"),
        (0, "filled"),
        (0, "pending"),
    ],
)
def test_broker_snapshot_enforces_order_status_fill_quantity_invariants(filled, status):
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 200,
    )
    state = broker.export_state()
    state["orders"][0]["filled_quantity"] = filled
    state["orders"][0]["status"] = status
    with pytest.raises(ValueError, match="状态与累计成交数量"):
        _broker().restore_state(state)


def test_broker_snapshot_rejects_boolean_or_invalid_fill_order_id():
    broker = _broker()
    broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    state = broker.export_state()
    state["fills"] = [{
        "order_id": True, "code": "sh600000", "side": "buy",
        "trade_date": "2025-01-02", "quantity": 100, "price": 10.0,
        "gross_amount": 1000.0, "commission": 0.0, "stamp_duty": 0.0,
        "transfer_fee": 0.0, "slippage": 0.0, "net_cash_change": -1000.0,
    }]
    with pytest.raises(ValueError, match="有效对应订单"):
        _broker().restore_state(state)


def test_broker_snapshot_rejects_non_string_fill_security_code():
    broker = _broker()
    broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    state = broker.export_state()
    state["fills"] = [{
        "order_id": 1, "code": None, "side": "buy",
        "trade_date": "2025-01-02", "quantity": 100, "price": 10.0,
        "gross_amount": 1000.0, "commission": 0.0, "stamp_duty": 0.0,
        "transfer_fee": 0.0, "slippage": 0.0, "net_cash_change": -1000.0,
    }]
    with pytest.raises(ValueError, match="证券代码无效"):
        _broker().restore_state(state)



@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("gross_amount", 999.0, "成交金额与成交价格/数量"),
        ("net_cash_change", -999.0, "净现金变动与成交金额/费用"),
    ],
)
def test_broker_snapshot_rejects_inconsistent_fill_accounting(field, value, message):
    broker = _broker()
    broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    state = broker.export_state()
    state["orders"][0].update({
        "status": "filled",
        "filled_quantity": 100,
        "gross_filled_amount": 1000.0,
    })
    state["fills"] = [{
        "order_id": 1, "code": "sh600000", "side": "buy",
        "trade_date": "2025-01-02", "quantity": 100, "price": 10.0,
        "gross_amount": 1000.0, "commission": 0.0, "stamp_duty": 0.0,
        "transfer_fee": 0.0, "slippage": 0.0, "net_cash_change": -1000.0,
    }]
    state["fills"][0][field] = value
    with pytest.raises(ValueError, match=message):
        _broker().restore_state(state)



@pytest.mark.parametrize("code", [None, "", "   ", 600000])
def test_market_order_rejects_invalid_security_code(code):
    with pytest.raises(ValueError, match="证券代码"):
        _broker().submit_market_order(
            code, "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
        )


@pytest.mark.parametrize("signal_date, execute_date", [
    (pd.Timestamp("2025-01-01"), date(2025, 1, 2)),
    (date(2025, 1, 1), pd.Timestamp("2025-01-02")),
])
def test_market_order_rejects_datetime_instead_of_pure_date(signal_date, execute_date):
    with pytest.raises(ValueError, match="纯 date"):
        _broker().submit_market_order(
            "sh600000", "buy", signal_date, execute_date, 100,
        )


def test_market_order_rejects_non_string_reason():
    with pytest.raises(ValueError, match="原因必须是字符串"):
        _broker().submit_market_order(
            "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
            reason=None,
        )


def test_broker_rejects_datetime_trade_date_before_mutating_order():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    with pytest.raises(ValueError, match="成交日期必须是纯 date"):
        broker.execute_order(
            order,
            {"open": 10.0, "high": 10.0, "low": 10.0, "volume": 10000,
             "_no_price_limit": True},
            pd.Timestamp("2025-01-02"),
        )
    assert order.attempt_count == 0
    assert broker.fills == []



def test_slippage_adjusted_buy_fill_is_capped_at_observed_session_high():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    fill = broker.execute_order(
        order,
        {
            "open": 10.0, "high": 10.005, "low": 9.995,
            "volume": 100_000, "_no_price_limit": True,
        },
        date(2025, 1, 2),
    )
    assert fill is not None
    assert fill.price == pytest.approx(10.005)


def test_slippage_adjusted_sell_fill_is_floored_at_observed_session_low():
    from ashare.backtest.models import Position

    broker = _broker()
    broker.portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
        buy_date=date(2025, 1, 1),
    )
    order = broker.submit_market_order(
        "sh600000", "sell", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    fill = broker.execute_order(
        order,
        {
            "open": 10.0, "high": 10.005, "low": 9.995,
            "volume": 100_000, "_no_price_limit": True,
        },
        date(2025, 1, 2),
    )
    assert fill is not None
    assert fill.price == pytest.approx(9.995)



def test_broker_rejects_ohlc_outside_verified_price_limit_band():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    fill = broker.execute_order(
        order,
        {
            "open": 10.0, "high": 11.01, "low": 9.5,
            "volume": 100_000, "upper_limit": 11.0, "lower_limit": 9.0,
        },
        date(2025, 1, 2),
    )
    assert fill is None
    assert order.status == "rejected"
    assert "超出当日涨跌停" in order.reject_reason
    assert broker.fills == []



@pytest.mark.parametrize("bad_status", ["trading", "halted", "", 1])
def test_broker_rejects_unknown_security_status_vocabulary(bad_status):
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    fill = broker.execute_order(
        order,
        {
            "open": 10.0, "high": 10.0, "low": 10.0,
            "volume": 100_000, "_no_price_limit": True,
            "security_status": bad_status,
        },
        date(2025, 1, 2),
    )
    assert fill is None
    assert order.status == "rejected"
    assert "状态值无效" in order.reject_reason


@pytest.mark.parametrize("bad_flag", ["true", 1, None])
def test_broker_rejects_non_boolean_no_price_limit_flag(bad_flag):
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    fill = broker.execute_order(
        order,
        {
            "open": 10.0, "high": 10.0, "low": 10.0,
            "volume": 100_000, "_no_price_limit": bad_flag,
        },
        date(2025, 1, 2),
    )
    assert fill is None
    assert order.status == "rejected"
    assert "_no_price_limit" in order.reject_reason



def test_multi_strategy_buy_fill_respects_each_sleeves_cash_after_fees():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 1000,
    )
    order.strategy_allocations = {"alpha": 0.5, "beta": 0.5}
    # 900 shares would cost about 4,502.55 per sleeve after fees, exceeding
    # the 4,500 cash available to each; 800 shares remain affordable.
    order._strategy_cash_available = {"alpha": 4_500.0, "beta": 4_500.0}

    fill = broker.execute_order(
        order,
        {
            "open": 10.0, "high": 10.0, "low": 10.0,
            "volume": 100_000, "_no_price_limit": True,
        },
        date(2025, 1, 2),
    )

    assert fill is not None
    assert fill.quantity == 800
    allocated_cost = (
        fill.gross_amount + fill.commission + fill.transfer_fee
    ) * 0.5
    assert allocated_cost <= 4_500.0



def test_multi_strategy_buy_cash_cap_uses_largest_remainder_share_allocation():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    order.strategy_allocations = {"alpha": 0.506, "beta": 0.494}
    total_cost = 1_000.0 + broker.fees.calculate("buy", 1_000.0)["total"]
    # Weight-based debits would fit exactly, but largest-remainder share
    # attribution gives alpha 51 shares and therefore 51% of the fill cost.
    order._strategy_cash_available = {
        "alpha": total_cost * 0.506,
        "beta": total_cost * 0.494,
    }

    fill = broker.execute_order(
        order,
        {
            "open": 10.0, "high": 10.0, "low": 10.0,
            "volume": 100_000, "_no_price_limit": True,
        },
        date(2025, 1, 2),
    )

    assert fill is None
    assert order.status == "rejected"
    assert broker.fills == []



def test_broker_rejects_sell_fill_when_fees_exceed_gross_proceeds():
    from ashare.backtest.commission import FeeSchedule
    from ashare.backtest.models import Position

    broker = _broker()
    broker.fees = FeeSchedule(
        commission_rate=0.0, min_commission=200.0,
        stamp_duty_rate=0.0, transfer_fee_rate=0.0,
    )
    broker.portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=1.0, last_price=1.0, market_value=100.0,
        buy_date=date(2025, 1, 1),
    )
    order = broker.submit_market_order(
        "sh600000", "sell", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    before_cash = broker.portfolio.cash

    fill = broker.execute_order(
        order,
        {
            "open": 1.0, "high": 1.0, "low": 1.0,
            "volume": 100_000, "_no_price_limit": True,
        },
        date(2025, 1, 2),
    )

    assert fill is None
    assert order.status == "rejected"
    assert "不足以覆盖" in order.reject_reason
    assert broker.portfolio.cash == before_cash
    assert broker.portfolio.positions["sh600000"].quantity == 100
    assert broker.fills == []



def test_broker_snapshot_rejects_out_of_order_fills_for_same_order():
    config = BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        strategy_name="test",
        initial_cash=100_000,
        commission_rate=0,
        min_commission=0,
        stamp_duty_rate=0,
        transfer_fee_rate=0,
        slippage_rate=0,
        max_participation_rate=0.1,
    )
    broker = SimulatedBroker(config, Portfolio(config.initial_cash), {})
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 2000
    )
    bar = {
        "open": 10.0, "high": 10.0, "low": 10.0,
        "volume": 10_000, "_no_price_limit": True,
    }
    assert broker.execute_order(order, bar, date(2025, 1, 2)) is not None
    assert broker.execute_order(order, bar, date(2025, 1, 3)) is not None

    state = broker.export_state()
    state["fills"].reverse()

    restored = SimulatedBroker(config, Portfolio(config.initial_cash), {})
    with pytest.raises(ValueError, match="成交日期顺序倒置"):
        restored.restore_state(state)



@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("signal_date", "2025-01-02", "执行日期必须晚于信号日期"),
        ("execute_date", "not-a-date", "信号日期/执行日期无效"),
        ("code", 600000, "证券代码必须是字符串"),
        ("reason", 123, "订单原因必须是字符串"),
        ("reject_reason", [], "拒绝原因必须是字符串"),
    ],
)
def test_broker_snapshot_rejects_invalid_order_identity_and_dates(
    field, value, message
):
    broker = _broker()
    broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100
    )
    state = broker.export_state()
    state["orders"][0][field] = value

    restored = _broker()
    before = restored.export_state()
    with pytest.raises(ValueError, match=message):
        restored.restore_state(state)
    assert restored.export_state() == before


def test_broker_snapshot_rejects_rejected_order_with_fills():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100
    )
    order.filled_quantity = 1
    order.status = "rejected"
    state = broker.export_state()

    with pytest.raises(ValueError, match="状态与累计成交数量不一致"):
        _broker().restore_state(state)


def test_broker_snapshot_rejects_strategy_allocations_duplicate_after_trim():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    order.strategy_allocations = {"alpha": 0.5, " alpha ": 0.5}

    with pytest.raises(ValueError, match="规范化后重复"):
        _broker().restore_state(broker.export_state())


def test_broker_snapshot_rejects_strategy_sell_names_duplicate_after_trim():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "sell", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    order.strategy_sell_names = ["alpha", " alpha "]

    with pytest.raises(ValueError, match="规范化后重复"):
        _broker().restore_state(broker.export_state())


def test_broker_snapshot_rejects_noncanonical_fill_date():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    state = broker.export_state()
    state["orders"][0].update({
        "status": "filled", "filled_quantity": 100,
        "gross_filled_amount": 1000.0,
    })
    state["fills"] = [{
        "order_id": 1, "code": "sh600000", "side": "buy",
        "trade_date": "20250102", "quantity": 100, "price": 10.0,
        "gross_amount": 1000.0, "commission": 0.0, "stamp_duty": 0.0,
        "transfer_fee": 0.0, "slippage": 0.0, "net_cash_change": -1000.0,
    }]

    with pytest.raises(ValueError, match="标准 ISO 日期"):
        _broker().restore_state(state)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("signal_date", "20250101"),
        ("execute_date", "2025-1-2"),
    ],
)
def test_broker_snapshot_rejects_noncanonical_order_dates(field, value):
    broker = _broker()
    broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100
    )
    state = broker.export_state()
    state["orders"][0][field] = value

    restored = _broker()
    before = restored.export_state()
    with pytest.raises(ValueError, match="标准 ISO 日期"):
        restored.restore_state(state)
    assert restored.export_state() == before


def test_broker_snapshot_rejects_order_quantity_above_signed_64_bit_range():
    broker = _broker()
    broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100
    )
    state = broker.export_state()
    state["orders"][0]["quantity"] = 2**63

    with pytest.raises(ValueError, match="订单编号/数量无效"):
        _broker().restore_state(state)


@pytest.mark.parametrize(
    ("method", "terminal_status"),
    [("cancel_order", "cancelled"), ("expire_order", "expired")],
)
def test_broker_can_close_pending_order_and_prevent_later_execution(
    method, terminal_status
):
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )

    assert getattr(broker, method)(order.order_id) is True
    assert order.status == terminal_status
    assert getattr(broker, method)(order.order_id) is False
    assert broker.execute_order(
        order,
        {"open": 10.0, "high": 10.0, "low": 10.0, "volume": 100_000,
         "_no_price_limit": True},
        date(2025, 1, 2),
    ) is None
    assert broker.fills == []


@pytest.mark.parametrize(
    ("method", "terminal_status"),
    [("cancel_order", "cancelled"), ("expire_order", "expired")],
)
def test_broker_closing_partially_filled_order_preserves_fills_and_snapshot(
    method, terminal_status
):
    config = BacktestConfig(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        strategy_name="test",
        initial_cash=100_000,
        commission_rate=0,
        min_commission=0,
        stamp_duty_rate=0,
        transfer_fee_rate=0,
        slippage_rate=0,
        max_participation_rate=0.1,
    )
    broker = SimulatedBroker(config, Portfolio(config.initial_cash), {})
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 2_000,
    )
    bar = {
        "open": 10.0, "high": 10.0, "low": 10.0,
        "volume": 10_000, "_no_price_limit": True,
    }
    first_fill = broker.execute_order(order, bar, date(2025, 1, 2))
    assert first_fill.quantity == 1_000
    assert order.status == "partially_filled"

    assert getattr(broker, method)(order.order_id, "manual close") is True
    assert order.status == terminal_status
    assert order.filled_quantity == 1_000
    assert broker.fills == [first_fill]

    restored = SimulatedBroker(config, Portfolio(config.initial_cash), {})
    restored.restore_state(broker.export_state())
    assert restored.orders[0].status == terminal_status
    assert restored.orders[0].filled_quantity == 1_000
    assert len(restored.fills) == 1


@pytest.mark.parametrize("order_id", [0, -1, True, "1"])
def test_broker_order_close_rejects_invalid_order_ids(order_id):
    broker = _broker()
    with pytest.raises(ValueError, match="订单编号"):
        broker.cancel_order(order_id)


def test_broker_order_close_rejects_missing_order_and_empty_reason():
    broker = _broker()
    with pytest.raises(KeyError, match="订单不存在"):
        broker.cancel_order(999)
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    with pytest.raises(ValueError, match="非空字符串"):
        broker.expire_order(order.order_id, "   ")


@pytest.mark.parametrize("quantity", [2**63, 2**80])
def test_market_order_rejects_quantity_above_signed_int64(quantity):
    broker = _broker()
    with pytest.raises(ValueError, match="int64"):
        broker.submit_market_order(
            "sh600000", "buy", date(2025, 1, 1),
            date(2025, 1, 2), quantity,
        )
    assert broker.orders == []
    assert broker.export_state()["next_order_id"] == 1


def _snapshot_with_fill_quantities(order_quantity, fill_quantities):
    broker = _broker()
    broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2),
        order_quantity,
    )
    state = broker.export_state()
    total = sum(fill_quantities)
    reconciled_quantity = min(total, order_quantity)
    state["orders"][0].update({
        "status": "filled" if reconciled_quantity == order_quantity else "partially_filled",
        "filled_quantity": reconciled_quantity,
        "gross_filled_amount": float(reconciled_quantity),
    })
    state["fills"] = [
        {
            "order_id": 1, "code": "sh600000", "side": "buy",
            "trade_date": "2025-01-02", "quantity": quantity,
            "price": 1.0, "gross_amount": float(quantity),
            "commission": 0.0, "stamp_duty": 0.0,
            "transfer_fee": 0.0, "slippage": 0.0,
            "net_cash_change": -float(quantity),
        }
        for quantity in fill_quantities
    ]
    return state


def test_broker_snapshot_rejects_single_fill_quantity_above_int64():
    state = _snapshot_with_fill_quantities(100, [2**63])
    with pytest.raises(ValueError, match="成交数量.*int64"):
        _broker().restore_state(state)


def test_broker_snapshot_rejects_aggregate_fill_quantity_above_int64():
    state = _snapshot_with_fill_quantities(2**63 - 1, [2**62, 2**62])
    with pytest.raises(ValueError, match="累计成交数量.*int64"):
        _broker().restore_state(state)



def test_broker_does_not_lock_fee_schedule_when_portfolio_rejects_fill(monkeypatch):
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    def reject_fill(_fill):
        raise ValueError("portfolio rejected fill")

    monkeypatch.setattr(broker.portfolio, "apply_buy", reject_fill)
    with pytest.raises(ValueError, match="portfolio rejected fill"):
        broker.execute_order(
            order,
            {
                "open": 10.0, "high": 10.0, "low": 10.0,
                "volume": 10_000, "_no_price_limit": True,
            },
            date(2025, 1, 2),
        )

    assert order.fee_schedule is None
    assert order.fee_schedule_source is None
    assert order.filled_quantity == 0
    assert broker.fills == []



def test_broker_snapshot_rejects_filled_order_without_locked_fee_schedule():
    broker = _broker()
    order = broker.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    fill = broker.execute_order(
        order,
        {
            "open": 10.0, "high": 10.0, "low": 10.0,
            "volume": 10_000, "_no_price_limit": True,
        },
        date(2025, 1, 2),
    )
    assert fill is not None
    assert order.fee_schedule is not None

    state = broker.export_state()
    state["orders"][0]["fee_schedule"] = None
    state["orders"][0]["fee_schedule_source"] = None

    restored = _broker()
    before = restored.export_state()
    with pytest.raises(ValueError, match="已有成交但缺少锁定的历史费率"):
        restored.restore_state(state)
    assert restored.export_state() == before



def test_broker_rejects_execution_of_foreign_order_without_mutation():
    owner = _broker()
    executor = _broker()
    order = owner.submit_market_order(
        "sh600000", "buy", date(2025, 1, 1), date(2025, 1, 2), 100,
    )
    owner_before = owner.export_state()
    executor_before = executor.export_state()
    owner_portfolio_before = owner.portfolio.export_state()
    executor_portfolio_before = executor.portfolio.export_state()

    with pytest.raises(ValueError, match="不属于当前模拟券商实例"):
        executor.execute_order(
            order,
            {
                "open": 10.0, "high": 10.0, "low": 10.0,
                "volume": 10_000, "_no_price_limit": True,
            },
            date(2025, 1, 2),
        )

    assert owner.export_state() == owner_before
    assert executor.export_state() == executor_before
    assert owner.portfolio.export_state() == owner_portfolio_before
    assert executor.portfolio.export_state() == executor_portfolio_before
