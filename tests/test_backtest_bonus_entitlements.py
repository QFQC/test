from datetime import date

import pandas as pd
import pytest

from ashare.backtest.models import BacktestError, Position
from ashare.backtest.portfolio import Portfolio
from ashare.backtest.market_events import load_corporate_actions, resolve_share_ex_date


def test_bonus_shares_are_valued_on_ex_date_but_not_sellable_until_credit():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )

    shares = portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )
    position = portfolio.positions["sh600000"]

    assert shares == 50
    assert position.quantity == 100
    assert position.pending_bonus_quantity == 50
    assert position.sellable_quantity == 100
    assert position.average_cost == pytest.approx(10.0 / 1.5)
    assert position.last_price == pytest.approx(10.0 / 1.5)
    assert position.market_value == pytest.approx(1_000.0)

    portfolio.roll_trade_day()
    assert position.sellable_quantity == 100

    valuation = portfolio.mark_to_market({"sh600000": 6.8}, date(2025, 1, 6))
    assert valuation["market_value"] == pytest.approx(1_020.0)

    assert portfolio.credit_bonus_shares("sh600000", 50, date(2025, 1, 10)) == 50
    assert position.quantity == 150
    assert position.pending_bonus_quantity == 0
    assert position.sellable_quantity == 150
    assert position.market_value == pytest.approx(1_020.0)


def test_pending_bonus_entitlement_survives_portfolio_checkpoint_round_trip():
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )

    restored = Portfolio(1.0)
    restored.restore_state(portfolio.export_state())
    position = restored.positions["sh600000"]

    assert position.quantity == 100
    assert position.pending_bonus_quantity == 50
    assert position.sellable_quantity == 100


def test_bonus_credit_rejects_duplicate_or_excess_credit():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )
    with pytest.raises(ValueError, match="待到账"):
        portfolio.credit_bonus_shares("sh600000", 51, date(2025, 1, 10))


def test_share_ex_date_can_be_inferred_from_next_trading_session():
    event = pd.Series({
        "record_date": pd.Timestamp("2025-01-03"),
        "share_ex_date": pd.NaT,
    })
    assert resolve_share_ex_date(
        event, [date(2025, 1, 3), date(2025, 1, 6), date(2025, 1, 7)]
    ) == date(2025, 1, 6)


def test_corporate_action_loader_rejects_invalid_explicit_share_ex_date(tmp_path):
    path = tmp_path / "actions.csv"
    pd.DataFrame([{
        "code": "sh600000",
        "record_date": "2025-01-03",
        "cash_pay_date": "",
        "share_credit_date": "2025-01-10",
        "share_ex_date": "not-a-date",
        "cash_per_share": 0,
        "share_ratio": 0.5,
    }]).to_csv(path, index=False)

    with pytest.raises(BacktestError, match="share_ex_date"):
        load_corporate_actions(
            path, ["sh600000"], date(2025, 1, 1), date(2025, 1, 31)
        )
