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
    assert len(ledger) == 3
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


def test_reconciliation_does_not_infer_latest_ledger_row_from_uuid_order():
    from datetime import datetime
    from ashare.database import PaperLedgerEntry, SessionLocal
    from ashare.paper_trading.service import reconcile_paper_account

    account = create_account("cash-equal-timestamp-audit", "1000")
    account_id = account["account_id"]
    timestamp = datetime.fromisoformat(account["created_at"])

    # Both entries share a timestamp. UUID lexical order is deliberately the
    # reverse of posting order, so it cannot identify the latest balance_after.
    with SessionLocal() as session, session.begin():
        session.add_all([
            PaperLedgerEntry(
                id="zzzzzzzz-0000-4000-8000-000000000001",
                account_id=account_id,
                idempotency_key="test-equal-ts-deposit",
                event_type="deposit",
                reference_id="deposit-equal-ts",
                amount=Decimal("100"),
                balance_after=Decimal("1100"),
                created_at=timestamp,
            ),
            PaperLedgerEntry(
                id="aaaaaaaa-0000-4000-8000-000000000001",
                account_id=account_id,
                idempotency_key="test-equal-ts-withdrawal",
                event_type="withdrawal",
                reference_id="withdrawal-equal-ts",
                amount=Decimal("-100"),
                balance_after=Decimal("1000"),
                created_at=timestamp,
            ),
        ])

    report = reconcile_paper_account(account_id)
    assert report["status"] == "consistent"
    assert report["cash_balance"] == "1000.0000"
    assert not any(
        item["code"] == "latest_ledger_balance_mismatch"
        for item in report["discrepancies"]
    )
