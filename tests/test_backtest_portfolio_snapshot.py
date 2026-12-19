from datetime import date

import pytest

from ashare.backtest.models import Position
from ashare.backtest.portfolio import Portfolio


def valid_snapshot():
    return {
        "schema_version": 1,
        "initial_cash": 10000.0,
        "cash": 5000.0,
        "positions": [{
            "code": "sh.600000",
            "quantity": 100,
            "sellable_quantity": 100,
            "pending_bonus_quantity": 0,
            "average_cost": 10.0,
            "last_price": 11.0,
            "market_value": 1100.0,
            "stale_sessions": 0,
            "valuation_status": "fresh",
            "buy_date": "2026-01-05",
            "last_price_date": "2026-01-06",
        }],
        "realized_trades": [],
        "dividend_receivables": {
            "event-1": {
                "code": "sh.600000",
                "amount": 12.5,
                "pay_date": "2026-02-01",
            },
        },
    }


@pytest.mark.parametrize(("field", "value"), [
    ("initial_cash", True),
    ("cash", False),
])
def test_portfolio_restore_rejects_boolean_cash_values(field, value):
    state = valid_snapshot()
    state[field] = value
    with pytest.raises(ValueError, match="数值"):
        Portfolio(1).restore_state(state)


@pytest.mark.parametrize(("field", "value"), [
    ("average_cost", True),
    ("last_price", False),
    ("market_value", True),
])
def test_portfolio_restore_rejects_boolean_position_numbers(field, value):
    state = valid_snapshot()
    state["positions"][0][field] = value
    with pytest.raises(ValueError, match="数值"):
        Portfolio(1).restore_state(state)


def test_portfolio_restore_rejects_boolean_receivable_amount():
    state = valid_snapshot()
    state["dividend_receivables"]["event-1"]["amount"] = True
    with pytest.raises(ValueError, match="数值"):
        Portfolio(1).restore_state(state)


def test_portfolio_restore_rejects_boolean_stale_session_count():
    state = valid_snapshot()
    state["positions"][0]["stale_sessions"] = True
    with pytest.raises(ValueError, match="持仓数量"):
        Portfolio(1).restore_state(state)


def test_portfolio_restore_accepts_valid_snapshot():
    portfolio = Portfolio(1)
    portfolio.restore_state(valid_snapshot())
    assert portfolio.cash == 5000.0
    assert portfolio.positions["sh.600000"].quantity == 100
    assert portfolio.dividend_receivables["event-1"]["amount"] == 12.5



def test_portfolio_restore_rejects_boolean_schema_version_without_mutation():
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="版本"):
        portfolio.restore_state(before | {"schema_version": True})
    assert portfolio.export_state() == before


@pytest.mark.parametrize("code", [600000, None, " "])
def test_portfolio_restore_rejects_non_string_security_identity(code):
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    state = before | {
        "positions": [{
            "code": code, "quantity": 100, "sellable_quantity": 0,
            "average_cost": 10.0, "last_price": 10.0, "market_value": 1_000.0,
            "pending_bonus_quantity": 0, "stale_sessions": 0,
            "valuation_status": "fresh",
        }]
    }
    with pytest.raises(ValueError, match="证券代码"):
        portfolio.restore_state(state)
    assert portfolio.export_state() == before


def test_portfolio_restore_rejects_non_string_dividend_event_identity():
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    state = before | {
        "dividend_receivables": {
            1: {"code": "sh600000", "amount": 10.0, "pay_date": "2025-01-10"}
        }
    }
    with pytest.raises(ValueError, match="事件编号"):
        portfolio.restore_state(state)
    assert portfolio.export_state() == before


@pytest.mark.parametrize("pay_date", ["20250110", "2025-1-10", 20250110])
def test_portfolio_restore_requires_canonical_iso_dividend_pay_date(pay_date):
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    state = before | {
        "dividend_receivables": {
            "event-1": {"code": "sh600000", "amount": 10.0, "pay_date": pay_date}
        }
    }
    with pytest.raises(ValueError, match="日期"):
        portfolio.restore_state(state)
    assert portfolio.export_state() == before



def test_share_ratio_adjustment_rejects_fractional_entitlement_without_mutation():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="零碎权益"):
        portfolio.apply_share_ratio_adjustment(
            "sh600000", 0.333, date(2025, 1, 6)
        )
    assert portfolio.export_state() == before


@pytest.mark.parametrize("ratio", [True, float("nan"), float("inf"), 0, -1, "2"])
def test_share_ratio_adjustment_rejects_invalid_ratio_without_mutation(ratio):
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="比例"):
        portfolio.apply_share_ratio_adjustment(
            "sh600000", ratio, date(2025, 1, 6)
        )
    assert portfolio.export_state() == before



@pytest.mark.parametrize("bad", [True, "1", float("nan"), float("inf"), -1])
def test_bonus_share_rejects_invalid_ratio_without_mutation(bad):
    from datetime import date
    from ashare.backtest.models import Position
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="比例"):
        portfolio.apply_bonus_shares("sh600000", 100, bad, date(2026, 1, 7))
    assert portfolio.export_state() == before


@pytest.mark.parametrize("bad", [True, "10", float("nan"), float("inf"), -1])
def test_rights_subscription_rejects_invalid_price_without_mutation(bad):
    from datetime import date
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="价格"):
        portfolio.apply_rights_subscription("sh600000", 100, 0.1, bad, date(2026, 1, 7))
    assert portfolio.export_state() == before


def test_rights_credit_rejects_invalid_cost_and_date_without_mutation():
    from datetime import date, datetime
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="成本"):
        portfolio.apply_rights_credit("sh600000", 100, float("nan"), date(2026, 1, 7))
    assert portfolio.export_state() == before
    with pytest.raises(ValueError, match="日期"):
        portfolio.apply_rights_credit("sh600000", 100, 1.0, datetime(2026, 1, 7))
    assert portfolio.export_state() == before


def test_delisting_settlement_rejects_invalid_date_without_mutation():
    from datetime import datetime
    from ashare.backtest.models import Position
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="日期"):
        portfolio.apply_delisting_cash_settlement("sh600000", 5.0, datetime(2026, 1, 7))
    assert portfolio.export_state() == before


def test_dividend_receivable_rejects_non_string_event_identity_without_mutation():
    from datetime import date
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="事件编号"):
        portfolio.accrue_cash_dividend(1, "sh600000", 100, 0.1, 0.1, date(2026, 2, 1))
    assert portfolio.export_state() == before



@pytest.mark.parametrize("quantity,ratio", [(0, 0.1), (100, 0)])
def test_zero_bonus_entitlement_is_a_valid_noop(quantity, ratio):
    from datetime import date
    from ashare.backtest.models import Position
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()
    assert portfolio.apply_bonus_shares(
        "sh600000", quantity, ratio, date(2026, 1, 7)
    ) == 0
    assert portfolio.export_state() == before



def test_rights_credit_overflow_does_not_create_empty_position():
    from datetime import date
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="成本/估值"):
        portfolio.apply_rights_credit(
            "sh600000", 2, 1e308, date(2026, 1, 7)
        )
    assert portfolio.export_state() == before


def test_rights_subscription_cash_overflow_or_insufficient_funds_is_atomic():
    from datetime import date
    portfolio = Portfolio(1.0)
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="资金不足"):
        portfolio.apply_rights_subscription(
            "sh600000", 100, 1.0, 1.0, date(2026, 1, 7)
        )
    assert portfolio.export_state() == before



def test_apply_buy_rejects_overflow_without_creating_position():
    from ashare.backtest.models import Fill
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    fill = Fill(
        order_id=1, code="sh600000", side="buy", trade_date=date(2026, 1, 7),
        quantity=1, price=1e308, gross_amount=1e308,
        commission=0.0, stamp_duty=0.0, transfer_fee=0.0,
        slippage=0.0, net_cash_change=-1e308,
    )
    with pytest.raises(ValueError, match="现金/持仓成本"):
        portfolio.apply_buy(fill)
    assert portfolio.export_state() == before


def test_apply_sell_rejects_overflow_without_mutation():
    from ashare.backtest.models import Fill
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=1e308, last_price=10.0, market_value=1_000.0,
        buy_date=date(2026, 1, 1),
    )
    before = portfolio.export_state()
    fill = Fill(
        order_id=1, code="sh600000", side="sell", trade_date=date(2026, 1, 7),
        quantity=100, price=10.0, gross_amount=1_000.0,
        commission=0.0, stamp_duty=0.0, transfer_fee=0.0,
        slippage=0.0, net_cash_change=1_000.0,
    )
    with pytest.raises(ValueError, match="损益无效"):
        portfolio.apply_sell(fill)
    assert portfolio.export_state() == before



def test_corporate_action_numeric_validation_rejects_unrepresentable_integer():
    portfolio = Portfolio(1_000.0)
    with pytest.raises(ValueError, match="有限数值"):
        portfolio.apply_cash_dividend("sh600000", 10, 10**10000)


@pytest.mark.parametrize("field,value", [
    ("quantity", True),
    ("quantity", 0),
    ("code", 600000),
    ("sell_date", "20260107"),
    ("cost_basis", -1.0),
    ("net_proceeds", float("inf")),
    ("pnl", 999.0),
    ("return", 0.5),
    ("exit_type", "unknown"),
])
def test_portfolio_restore_rejects_corrupt_realized_trade_without_mutation(field, value):
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    trade = {
        "code": "sh600000",
        "buy_date": "2026-01-05",
        "sell_date": "2026-01-07",
        "quantity": 100,
        "cost_basis": 1_000.0,
        "net_proceeds": 1_100.0,
        "pnl": 100.0,
        "return": 0.1,
        "exit_type": "market_sell",
    }
    trade[field] = value
    state = valid_snapshot() | {"realized_trades": [trade]}

    with pytest.raises(ValueError):
        portfolio.restore_state(state)

    assert portfolio.export_state() == before


def test_portfolio_restore_accepts_valid_market_sell_and_delisting_realized_records():
    portfolio = Portfolio(1_000.0)
    rows = [
        {
            "code": "sh600000", "buy_date": "2026-01-05",
            "sell_date": "2026-01-07", "quantity": 100,
            "cost_basis": 1_000.0, "net_proceeds": 1_100.0,
            "pnl": 100.0, "return": 0.1, "exit_type": "market_sell",
        },
        {
            "code": "sz000001", "buy_date": None,
            "sell_date": "2026-01-07", "quantity": 100,
            "cost_basis": 0.0, "net_proceeds": 0.0,
            "pnl": 0.0, "return": None,
            "exit_type": "delisting_cash_settlement",
        },
    ]

    portfolio.restore_state(valid_snapshot() | {"realized_trades": rows})

    assert portfolio.realized_trades == rows



def test_portfolio_restore_accepts_negative_net_proceeds_when_minimum_fee_exceeds_gross():
    portfolio = Portfolio(1_000.0)
    row = {
        "code": "sh600000",
        "buy_date": "2026-01-05",
        "sell_date": "2026-01-07",
        "quantity": 1,
        "cost_basis": 10.0,
        "net_proceeds": -4.0,
        "pnl": -14.0,
        "return": -1.4,
        "exit_type": "market_sell",
    }

    portfolio.restore_state(valid_snapshot() | {"realized_trades": [row]})

    assert portfolio.realized_trades == [row]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("quantity", 2**63),
        ("sellable_quantity", 2**63),
        ("pending_bonus_quantity", 2**63),
        ("quantity", 2**63 - 1),
    ],
)
def test_portfolio_restore_rejects_position_quantity_outside_int64(field, value):
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    state = valid_snapshot()
    state["positions"][0][field] = value
    if field == "quantity" and value == 2**63 - 1:
        state["positions"][0]["pending_bonus_quantity"] = 1

    with pytest.raises(ValueError, match="持仓数量"):
        portfolio.restore_state(state)
    assert portfolio.export_state() == before


@pytest.mark.parametrize("action", ["bonus", "rights", "split", "exchange"])
def test_portfolio_corporate_actions_reject_share_quantity_overflow_atomically(action):
    portfolio = Portfolio(1_000_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000",
        quantity=2**62,
        sellable_quantity=2**62,
        average_cost=1.0,
        last_price=1.0,
        market_value=float(2**62),
        buy_date=date(2026, 1, 1),
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="int64"):
        if action == "bonus":
            portfolio.apply_bonus_shares(
                "sh600000", 2**62, 1.0, date(2026, 1, 2), sellable=False,
            )
        elif action == "rights":
            portfolio.apply_rights_credit(
                "sh600000", 2**62, 1.0, date(2026, 1, 2),
            )
        elif action == "split":
            portfolio.apply_share_ratio_adjustment(
                "sh600000", 2.0, date(2026, 1, 2),
            )
        else:
            portfolio.apply_share_exchange(
                "sh600000", "sh600001", 2.0, 1.0, date(2026, 1, 2),
            )

    assert portfolio.export_state() == before


def test_share_exchange_rejects_cash_overflow_before_mutating_portfolio():
    portfolio = Portfolio(1.7e308)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=1, sellable_quantity=1,
        average_cost=1.0, last_price=1.0, market_value=1.0,
        buy_date=date(2026, 1, 1),
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="有限数值范围"):
        portfolio.apply_share_exchange(
            "sh600000", "sh600001", 1.5, 1e308, date(2026, 1, 2),
        )

    assert portfolio.export_state() == before


def test_share_exchange_rejects_target_valuation_overflow_before_mutation():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=2, sellable_quantity=2,
        average_cost=1.0, last_price=1.0, market_value=2.0,
        buy_date=date(2026, 1, 1),
    )
    portfolio.positions["sh600001"] = Position(
        code="sh600001", quantity=1, sellable_quantity=1,
        average_cost=1.0, last_price=1e308, market_value=1e308,
        buy_date=date(2026, 1, 1),
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="有限数值范围"):
        portfolio.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 0.0, date(2026, 1, 2),
        )

    assert portfolio.export_state() == before


def test_share_exchange_rejects_cost_overflow_before_mutating_portfolio():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=2, sellable_quantity=2,
        average_cost=1e308, last_price=1.0, market_value=2.0,
        buy_date=date(2026, 1, 1),
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="有限数值范围"):
        portfolio.apply_share_exchange(
            "sh600000", "sh600001", 0.5, 0.0, date(2026, 1, 2),
        )

    assert portfolio.export_state() == before


@pytest.mark.parametrize(
    "quantity,pending_bonus_quantity",
    [
        (2**63 - 1, 0),
        (2**63 - 2, 1),
    ],
)
def test_portfolio_buy_rejects_accumulated_int64_quantity_overflow_atomically(
    quantity, pending_bonus_quantity,
):
    from ashare.backtest.models import Fill

    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=quantity, sellable_quantity=0,
        pending_bonus_quantity=pending_bonus_quantity,
        average_cost=1.0, last_price=1.0, market_value=float(quantity),
    )
    before = portfolio.export_state()
    fill = Fill(
        order_id=1, code="sh600000", side="buy", trade_date=date(2026, 1, 2),
        quantity=1, price=1.0, gross_amount=1.0, commission=0.0,
        stamp_duty=0.0, transfer_fee=0.0, slippage=0.0,
        net_cash_change=-1.0,
    )

    with pytest.raises(ValueError, match="int64"):
        portfolio.apply_buy(fill)

    assert portfolio.export_state() == before


@pytest.mark.parametrize("bad_price", [float("nan"), float("inf"), -1.0, True])
def test_mark_to_market_rejects_invalid_quotes_without_partial_mutation(bad_price):
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=9.0, market_value=900.0,
        stale_sessions=2, valuation_status="stale",
    )
    portfolio.positions["sz000001"] = Position(
        code="sz000001", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="估值价格"):
        portfolio.mark_to_market(
            {"sh600000": 11.0, "sz000001": bad_price},
            date(2026, 1, 7),
        )

    assert portfolio.export_state() == before


def test_mark_to_market_rejects_non_finite_position_value_without_mutation():
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=2**63 - 1, sellable_quantity=0,
        average_cost=1.0, last_price=1.0, market_value=1.0,
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="有限数值范围"):
        portfolio.mark_to_market({"sh600000": 1e308}, date(2026, 1, 7))

    assert portfolio.export_state() == before


def test_mark_to_market_rejects_invalid_status_without_mutation():
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=9.0, market_value=900.0,
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="证券状态"):
        portfolio.mark_to_market(
            {"sh600000": 10.0}, date(2026, 1, 7),
            statuses={"sh600000": "halted_typo"},
        )

    assert portfolio.export_state() == before


@pytest.mark.parametrize(
    "quantity,sellable_quantity,pending_bonus_quantity",
    [
        (2**63, 2**63, 0),
        (2**63 - 1, 2**63 - 1, 1),
        (100, 101, 0),
    ],
)
def test_portfolio_sell_rejects_corrupt_position_bounds_atomically(
    quantity, sellable_quantity, pending_bonus_quantity,
):
    from ashare.backtest.models import Fill

    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=quantity,
        sellable_quantity=sellable_quantity,
        pending_bonus_quantity=pending_bonus_quantity,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()
    fill = Fill(
        order_id=1, code="sh600000", side="sell", trade_date=date(2026, 1, 2),
        quantity=1, price=10.0, gross_amount=10.0, commission=0.0,
        stamp_duty=0.0, transfer_fee=0.0, slippage=0.0,
        net_cash_change=10.0,
    )

    with pytest.raises(ValueError):
        portfolio.apply_sell(fill)

    assert portfolio.export_state() == before


@pytest.mark.parametrize(
    "initial_cash",
    [True, False, 0, -1, "1000", float("nan"), float("inf"), float("-inf")],
)
def test_portfolio_constructor_rejects_invalid_initial_cash(initial_cash):
    with pytest.raises(ValueError, match="初始资金"):
        Portfolio(initial_cash)


def test_portfolio_constructor_accepts_positive_finite_initial_cash():
    portfolio = Portfolio(12_345.67)
    assert portfolio.initial_cash == pytest.approx(12_345.67)
    assert portfolio.cash == pytest.approx(12_345.67)


@pytest.mark.parametrize(
    "quantity,sellable_quantity,pending_bonus_quantity",
    [
        (2**63, 0, 0),
        (2**63 - 1, 0, 1),
        (100, 101, 0),
    ],
)
def test_roll_trade_day_rejects_invalid_position_bounds_atomically(
    quantity, sellable_quantity, pending_bonus_quantity,
):
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=0,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.positions["sz000001"] = Position(
        code="sz000001", quantity=quantity,
        sellable_quantity=sellable_quantity,
        pending_bonus_quantity=pending_bonus_quantity,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError):
        portfolio.roll_trade_day()

    assert portfolio.export_state() == before


def test_roll_trade_day_releases_all_valid_positions_together():
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=0,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.positions["sz000001"] = Position(
        code="sz000001", quantity=200, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=2_000.0,
    )

    portfolio.roll_trade_day()

    assert portfolio.positions["sh600000"].sellable_quantity == 100
    assert portfolio.positions["sz000001"].sellable_quantity == 200


@pytest.mark.parametrize(
    "field,value",
    [
        ("stale_sessions", 2**63),
        ("stale_sessions", 10**100),
        ("valuation_status", "fresh_typo"),
        ("valuation_status", ""),
    ],
)
def test_portfolio_restore_rejects_invalid_valuation_state(field, value):
    state = valid_snapshot()
    state["positions"][0][field] = value
    portfolio = Portfolio(1.0)
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="持仓数量/价格/成本无效"):
        portfolio.restore_state(state)

    assert portfolio.export_state() == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("quantity", 2**63),
        ("pending_bonus_quantity", 2**63),
        ("sellable_quantity", 101),
        ("average_cost", float("inf")),
        ("average_cost", -1.0),
    ],
)
def test_delisting_settlement_rejects_invalid_position_state_atomically(field, value):
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    setattr(portfolio.positions["sh600000"], field, value)
    before = portfolio.export_state()

    with pytest.raises(ValueError):
        portfolio.apply_delisting_cash_settlement(
            "sh600000", 5.0, date(2025, 1, 3),
        )

    assert portfolio.export_state() == before


def test_delisting_settlement_rejects_derived_pnl_overflow_atomically():
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=2, sellable_quantity=2,
        average_cost=1.7e308, last_price=1.0, market_value=2.0,
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="损益"):
        portfolio.apply_delisting_cash_settlement(
            "sh600000", 1.0, date(2025, 1, 3),
        )

    assert portfolio.export_state() == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("quantity", -1),
        ("pending_bonus_quantity", 2**63),
        ("sellable_quantity", 101),
        ("average_cost", float("nan")),
        ("last_price", -1.0),
    ],
)
def test_share_ratio_adjustment_rejects_invalid_source_state_atomically(field, value):
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    setattr(portfolio.positions["sh600000"], field, value)
    before = portfolio.export_state()

    with pytest.raises(ValueError):
        portfolio.apply_share_ratio_adjustment(
            "sh600000", 2.0, date(2025, 1, 3),
        )

    assert portfolio.export_state() == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("quantity", -1),
        ("pending_bonus_quantity", 1),
        ("sellable_quantity", 101),
        ("average_cost", float("inf")),
        ("last_price", -1.0),
    ],
)
def test_share_exchange_rejects_invalid_source_state_atomically(field, value):
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    setattr(portfolio.positions["sh600000"], field, value)
    before = portfolio.export_state()

    with pytest.raises(ValueError):
        portfolio.apply_share_exchange(
            "sh600000", "sh600001", 1.5, 5.0, date(2025, 1, 3),
        )

    assert portfolio.export_state() == before


def test_share_exchange_rejects_target_sellable_above_physical_shares():
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.positions["sh600001"] = Position(
        code="sh600001", quantity=100, sellable_quantity=101,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="目标证券可卖数量超过实际持仓数量"):
        portfolio.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 5.0, date(2025, 1, 3),
        )

    assert portfolio.export_state() == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("last_price", float("nan")),
        ("last_price", -1.0),
        ("stale_sessions", 2**63),
        ("valuation_status", "invalid-state"),
    ],
)
def test_share_exchange_rejects_invalid_target_valuation_state_atomically(field, value):
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.positions["sh600001"] = Position(
        code="sh600001", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    setattr(portfolio.positions["sh600001"], field, value)
    before = portfolio.export_state()

    with pytest.raises(ValueError):
        portfolio.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 5.0, date(2025, 1, 3),
        )

    assert portfolio.export_state() == before


@pytest.mark.parametrize("action", ["share_exchange", "rights_credit"])
def test_portfolio_restores_corporate_action_estimated_valuation(action):
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0,
        last_price=0.0 if action == "rights_credit" else 10.0,
        market_value=0.0 if action == "rights_credit" else 1_000.0,
    )
    if action == "share_exchange":
        portfolio.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 5.0, date(2025, 1, 3),
        )
        target_code = "sh600001"
    else:
        portfolio.apply_rights_credit(
            "sh600000", 100, 500.0, date(2025, 1, 3),
        )
        target_code = "sh600000"

    assert portfolio.positions[target_code].valuation_status == "corporate_action_estimate"
    restored = Portfolio(1.0)
    restored.restore_state(portfolio.export_state())
    assert restored.export_state() == portfolio.export_state()


@pytest.mark.parametrize(
    "field,value",
    [
        ("quantity", -1),
        ("pending_bonus_quantity", 2**63),
        ("sellable_quantity", 101),
        ("average_cost", float("nan")),
        ("average_cost", -1.0),
        ("last_price", -1.0),
    ],
)
def test_rights_credit_rejects_invalid_existing_position_atomically(field, value):
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    setattr(portfolio.positions["sh600000"], field, value)
    before = portfolio.export_state()

    with pytest.raises(ValueError):
        portfolio.apply_rights_credit(
            "sh600000", 100, 5.0, date(2025, 1, 3),
        )

    assert portfolio.export_state() == before


@pytest.mark.parametrize(
    ("eligible_quantity", "ratio", "method"),
    [
        (3, 0.5, "bonus"),
        (3, 0.5, "rights"),
    ],
)
def test_corporate_action_fractional_share_entitlement_is_not_truncated(
    eligible_quantity, ratio, method,
):
    from datetime import date
    from ashare.backtest.models import Position

    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=eligible_quantity,
        sellable_quantity=eligible_quantity, average_cost=10.0,
        last_price=10.0, market_value=eligible_quantity * 10.0,
    )
    before = portfolio.export_state()

    with pytest.raises(ValueError, match="零碎权益"):
        if method == "bonus":
            portfolio.apply_bonus_shares(
                "sh600000", eligible_quantity, ratio, date(2026, 1, 7),
            )
        else:
            portfolio.apply_rights_subscription(
                "sh600000", eligible_quantity, ratio, 5.0, date(2026, 1, 7),
            )

    assert portfolio.export_state() == before
