from decimal import Decimal

import pytest

from ashare.paper_trading.service import (
    apply_cash_movement,
    create_account,
    get_account,
    list_ledger,
)


def test_cash_deposit_and_withdrawal_are_atomic_and_idempotent():
    account = create_account("cash-ledger-test", "10000")
    account_id = account["account_id"]

    deposited = apply_cash_movement(
        account_id, "deposit-001", "deposit", "2500"
    )
    assert Decimal(deposited["cash_balance"]) == Decimal("12500")
    assert deposited["idempotent_replay"] is False

    replay = apply_cash_movement(
        account_id, "deposit-001", "deposit", "2500"
    )
    assert replay["idempotent_replay"] is True
    assert Decimal(get_account(account_id)["cash_balance"]) == Decimal("12500")

    withdrawn = apply_cash_movement(
        account_id, "withdraw-001", "withdrawal", "3000"
    )
    assert Decimal(withdrawn["cash_balance"]) == Decimal("9500")

    ledger = list_ledger(account_id, limit=100)
    keys = [row["idempotency_key"] for row in ledger]
    assert len(keys) == len(set(keys))
    assert sum(1 for row in ledger if row["event_type"] == "deposit") == 2
    assert sum(1 for row in ledger if row["event_type"] == "withdrawal") == 1


def test_cash_withdrawal_cannot_consume_reserved_buying_power():
    account = create_account("cash-reserve-test", "10000")
    account_id = account["account_id"]

    # A reserved amount is protected even if the total cash balance is higher.
    from ashare.database import PaperAccount, SessionLocal

    with SessionLocal() as session, session.begin():
        row = session.get(PaperAccount, account_id)
        row.reserved_cash = Decimal("7000")

    with pytest.raises(ValueError, match="可用资金不足"):
        apply_cash_movement(account_id, "withdraw-too-much", "withdrawal", "3001")

    assert Decimal(get_account(account_id)["cash_balance"]) == Decimal("10000")
    assert len(list_ledger(account_id, limit=100)) == 1


def test_cash_idempotency_key_rejects_parameter_reuse():
    account = create_account("cash-idempotency-test", "10000")
    account_id = account["account_id"]

    apply_cash_movement(account_id, "same-id", "deposit", "100")
    with pytest.raises(ValueError, match="已用于不同资金操作"):
        apply_cash_movement(account_id, "same-id", "deposit", "200")
    with pytest.raises(ValueError, match="已用于不同资金操作"):
        apply_cash_movement(account_id, "same-id", "withdrawal", "100")
