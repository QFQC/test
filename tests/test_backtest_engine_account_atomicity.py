from types import SimpleNamespace

import pytest

from ashare.backtest.models import BacktestError
from ashare.backtest.engine import _publish_staged_account_state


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
