import pytest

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
