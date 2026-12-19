from datetime import date
from types import SimpleNamespace

import pytest

from ashare.backtest.engine import _assert_no_unresolved_delisted_positions
from ashare.backtest.models import BacktestError


def _portfolio(*positions):
    return SimpleNamespace(
        positions={position.code: position for position in positions}
    )


def _position(code, status, quantity=100, pending_bonus_quantity=0):
    return SimpleNamespace(
        code=code,
        valuation_status=status,
        quantity=quantity,
        pending_bonus_quantity=pending_bonus_quantity,
        last_price_date=date(2024, 1, 5),
    )


def test_backtest_rejects_unsettled_delisted_position_at_finalization():
    portfolio = _portfolio(
        _position("600001", "delisted", quantity=100, pending_bonus_quantity=20)
    )

    with pytest.raises(BacktestError, match="不能作为可实现资产"):
        _assert_no_unresolved_delisted_positions(portfolio)


def test_backtest_finalization_allows_settled_and_non_delisted_positions():
    portfolio = _portfolio(
        _position("600002", "fresh"),
        _position("600003", "stale"),
    )

    _assert_no_unresolved_delisted_positions(portfolio)


def test_backtest_finalization_ignores_zero_quantity_delisted_position():
    portfolio = _portfolio(_position("600004", "delisted", quantity=0))

    _assert_no_unresolved_delisted_positions(portfolio)


def test_backtest_finalization_uses_security_master_delisting_date():
    portfolio = _portfolio(_position("600005", "stale"))

    with pytest.raises(BacktestError, match="不能作为可实现资产"):
        _assert_no_unresolved_delisted_positions(
            portfolio,
            metadata={"600005": {"delisting_date": "2024-01-04"}},
            end_date=date(2024, 1, 5),
        )


def test_backtest_finalization_does_not_treat_future_delisting_as_current():
    portfolio = _portfolio(_position("600006", "fresh"))

    _assert_no_unresolved_delisted_positions(
        portfolio,
        metadata={"600006": {"delisting_date": "2024-01-06"}},
        end_date=date(2024, 1, 5),
    )
