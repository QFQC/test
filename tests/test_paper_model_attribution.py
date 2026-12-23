from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ashare.database import (
    PaperFill,
    PaperLedgerEntry,
    PaperOrder,
    PaperPosition,
    SessionLocal,
)
from ashare.paper_trading.service import (
    _assert_candidate_order_attribution,
    _order_attribution_matches,
    create_account,
    apply_cash_movement,
    list_fills,
    reconcile_paper_account,
)


def test_candidate_order_attribution_uses_structured_identity_not_reason_only():
    valid = SimpleNamespace(
        model_version_id=42,
        model_comparison_run_id=None,
        model_comparison_role="candidate",
        reason="stock-pool-model:42;scheduled rebalance",
    )
    _assert_candidate_order_attribution(valid, 42)

    reason_only = SimpleNamespace(
        model_version_id=None,
        model_comparison_run_id=None,
        model_comparison_role=None,
        reason="stock-pool-model:42;scheduled rebalance",
    )
    with pytest.raises(ValueError, match="结构化归因缺失"):
        _assert_candidate_order_attribution(reason_only, 42)


def test_paired_order_attribution_requires_exact_run_role_and_version():
    valid = SimpleNamespace(
        model_version_id=42,
        model_comparison_run_id=9,
        model_comparison_role="incumbent",
        reason="stock-pool-pair:9:incumbent:42;scheduled rebalance",
    )
    _assert_candidate_order_attribution(
        valid, None,
        paired_comparison_run_id=9,
        paired_comparison_role="incumbent",
        paired_model_version_id=42,
    )

    swapped_role = SimpleNamespace(
        model_version_id=42,
        model_comparison_run_id=9,
        model_comparison_role="candidate",
        reason="stock-pool-pair:9:incumbent:42;scheduled rebalance",
    )
    with pytest.raises(ValueError, match="结构化归因缺失"):
        _assert_candidate_order_attribution(
            swapped_role, None,
            paired_comparison_run_id=9,
            paired_comparison_role="incumbent",
            paired_model_version_id=42,
        )


def test_fill_inherits_and_exposes_immutable_model_attribution(reset_global_test_database):
    account_id = create_account("fill-attribution", "10000")["account_id"]
    order_id = str(uuid4())
    now = datetime(2026, 12, 21, 10, 0)
    with SessionLocal() as session, session.begin():
        session.add(PaperOrder(
            id=order_id,
            account_id=account_id,
            client_order_id="attribution-order-1",
            code="sh600000",
            side="buy",
            order_type="limit",
            quantity=100,
            limit_price=Decimal("10"),
            expires_on=None,
            status="filled",
            filled_quantity=100,
            average_fill_price=Decimal("10"),
            cumulative_fees=Decimal("0"),
            reserved_amount=Decimal("0"),
            reason="stock-pool-pair:9:candidate:42;scheduled rebalance",
            model_version_id=42,
            model_comparison_run_id=9,
            model_comparison_role="candidate",
            version=2,
            created_at=now,
            updated_at=now,
        ))
        session.flush()
        session.add(PaperFill(
            id=str(uuid4()),
            account_id=account_id,
            order_id=order_id,
            idempotency_key="fill-attribution-1",
            code="sh600000",
            side="buy",
            trade_date=date(2026, 12, 22),
            quantity=100,
            price=Decimal("10"),
            gross_amount=Decimal("1000"),
            commission=Decimal("0"),
            stamp_duty=Decimal("0"),
            transfer_fee=Decimal("0"),
            slippage=Decimal("0"),
            net_cash_change=Decimal("-1000"),
            market_snapshot_id="sh600000:2026-12-22:baostock:baostock",
            model_version_id=42,
            model_comparison_run_id=9,
            model_comparison_role="candidate",
            created_at=datetime(2026, 12, 22, 9, 30),
        ))
        session.add(PaperPosition(
            account_id=account_id,
            code="sh600000",
            quantity=100,
            sellable_quantity=0,
            average_cost=Decimal("10"),
            version=1,
            updated_at=datetime(2026, 12, 22, 9, 30),
        ))

    rows = list_fills(account_id, order_id=order_id)
    assert rows is not None and len(rows) == 1
    assert rows[0]["model_version_id"] == 42
    assert rows[0]["model_comparison_run_id"] == 9
    assert rows[0]["model_comparison_role"] == "candidate"
    report = reconcile_paper_account(account_id)
    assert report is not None
    assert "fill_model_attribution_mismatch" not in {
        item["code"] for item in report["discrepancies"]
    }


def test_reconcile_fails_closed_on_fill_model_attribution_mismatch(reset_global_test_database):
    account_id = create_account("fill-attribution-mismatch", "10000")["account_id"]
    order_id = str(uuid4())
    now = datetime(2026, 12, 21, 10, 0)
    with SessionLocal() as session, session.begin():
        session.add(PaperOrder(
            id=order_id,
            account_id=account_id,
            client_order_id="attribution-order-2",
            code="sh600000",
            side="buy",
            order_type="limit",
            quantity=100,
            limit_price=Decimal("10"),
            expires_on=None,
            status="filled",
            filled_quantity=100,
            average_fill_price=Decimal("10"),
            cumulative_fees=Decimal("0"),
            reserved_amount=Decimal("0"),
            reason="stock-pool-pair:9:candidate:42;scheduled rebalance",
            model_version_id=42,
            model_comparison_run_id=9,
            model_comparison_role="candidate",
            version=2,
            created_at=now,
            updated_at=now,
        ))
        session.flush()
        session.add(PaperFill(
            id=str(uuid4()),
            account_id=account_id,
            order_id=order_id,
            idempotency_key="fill-attribution-2",
            code="sz000001",
            side="buy",
            trade_date=date(2026, 12, 22),
            quantity=100,
            price=Decimal("10"),
            gross_amount=Decimal("1000"),
            commission=Decimal("0"),
            stamp_duty=Decimal("0"),
            transfer_fee=Decimal("0"),
            slippage=Decimal("0"),
            net_cash_change=Decimal("-1000"),
            market_snapshot_id="sh600000:2026-12-22:baostock:baostock",
            model_version_id=43,
            model_comparison_run_id=9,
            model_comparison_role="candidate",
            created_at=datetime(2026, 12, 22, 9, 30),
        ))
        session.add(PaperPosition(
            account_id=account_id,
            code="sh600000",
            quantity=100,
            sellable_quantity=0,
            average_cost=Decimal("10"),
            version=1,
            updated_at=datetime(2026, 12, 22, 9, 30),
        ))

    report = reconcile_paper_account(account_id)
    assert report is not None
    assert "fill_model_attribution_mismatch" in {
        item["code"] for item in report["discrepancies"]
    }
    assert "fill_order_identity_mismatch" in {
        item["code"] for item in report["discrepancies"]
    }



def test_paper_order_idempotency_requires_exact_structured_model_attribution():
    order = SimpleNamespace(
        model_version_id=42,
        model_comparison_run_id=9,
        model_comparison_role="candidate",
    )
    assert _order_attribution_matches(
        order, model_version_id=42, comparison_run_id=9,
        comparison_role="candidate",
    )
    assert not _order_attribution_matches(
        order, model_version_id=43, comparison_run_id=9,
        comparison_role="candidate",
    )
    assert not _order_attribution_matches(
        order, model_version_id=42, comparison_run_id=9,
        comparison_role="incumbent",
    )
    assert not _order_attribution_matches(
        order, model_version_id=42, comparison_run_id=None,
        comparison_role="candidate",
    )



def test_reconcile_flags_ambiguous_legacy_model_order_without_structured_attribution(reset_global_test_database):
    account_id = create_account("legacy-model-attribution", "10000")["account_id"]
    order_id = str(uuid4())
    with SessionLocal() as session, session.begin():
        session.add(PaperOrder(
            id=order_id,
            account_id=account_id,
            client_order_id="legacy-model-order-1",
            code="sh600000",
            side="buy",
            order_type="limit",
            quantity=100,
            limit_price=Decimal("10"),
            expires_on=None,
            status="cancelled",
            filled_quantity=0,
            average_fill_price=Decimal("0"),
            cumulative_fees=Decimal("0"),
            reserved_amount=Decimal("0"),
            reason="stock-pool-pair:9:candidate:42;legacy row",
            model_version_id=None,
            model_comparison_run_id=None,
            model_comparison_role=None,
            version=1,
            created_at=datetime(2026, 12, 21, 10, 0),
            updated_at=datetime(2026, 12, 21, 10, 1),
        ))

    report = reconcile_paper_account(account_id)
    assert report is not None
    incomplete = [
        item for item in report["discrepancies"]
        if item["code"] == "order_model_attribution_incomplete"
    ]
    assert len(incomplete) == 1
    assert incomplete[0]["order_id"] == order_id
    assert incomplete[0]["model_version_id"] is None


@pytest.mark.parametrize(
    ("fill_model_version_id", "fill_comparison_run_id", "fill_comparison_role"),
    [
        (43, 9, "candidate"),
        (42, 10, "candidate"),
        (42, 9, "incumbent"),
    ],
)
def test_reconcile_fails_closed_on_any_fill_model_attribution_mismatch(
    reset_global_test_database,
    fill_model_version_id,
    fill_comparison_run_id,
    fill_comparison_role,
):
    account_id = create_account("fill-attribution-mismatch", "10000")["account_id"]
    order_id = str(uuid4())
    now = datetime(2026, 12, 21, 10, 0)
    with SessionLocal() as session, session.begin():
        session.add(PaperOrder(
            id=order_id,
            account_id=account_id,
            client_order_id="attribution-role-order",
            code="sh600000",
            side="buy",
            order_type="limit",
            quantity=100,
            limit_price=Decimal("10"),
            expires_on=None,
            status="filled",
            filled_quantity=100,
            average_fill_price=Decimal("10"),
            cumulative_fees=Decimal("0"),
            reserved_amount=Decimal("0"),
            reason="stock-pool-pair:9:candidate:42;scheduled rebalance",
            model_version_id=42,
            model_comparison_run_id=9,
            model_comparison_role="candidate",
            version=2,
            created_at=now,
            updated_at=now,
        ))
        session.flush()
        session.add(PaperFill(
            id=str(uuid4()),
            account_id=account_id,
            order_id=order_id,
            idempotency_key="attribution-role-fill",
            code="sh600000",
            side="buy",
            trade_date=date(2026, 12, 22),
            quantity=100,
            price=Decimal("10"),
            gross_amount=Decimal("1000"),
            commission=Decimal("0"),
            stamp_duty=Decimal("0"),
            transfer_fee=Decimal("0"),
            slippage=Decimal("0"),
            net_cash_change=Decimal("-1000"),
            market_snapshot_id="sh600000:2026-12-22:baostock:baostock",
            model_version_id=fill_model_version_id,
            model_comparison_run_id=fill_comparison_run_id,
            model_comparison_role=fill_comparison_role,
            created_at=datetime(2026, 12, 22, 9, 30),
        ))
        session.add(PaperPosition(
            account_id=account_id,
            code="sh600000",
            quantity=100,
            sellable_quantity=0,
            average_cost=Decimal("10"),
            version=1,
            updated_at=datetime(2026, 12, 22, 9, 30),
        ))

    report = reconcile_paper_account(account_id)
    assert report is not None
    mismatches = [
        item for item in report["discrepancies"]
        if item["code"] == "fill_model_attribution_mismatch"
    ]
    assert len(mismatches) == 1
    assert mismatches[0]["order_model_version_id"] == 42
    assert mismatches[0]["fill_model_version_id"] == fill_model_version_id
    assert mismatches[0]["order_comparison_run_id"] == 9
    assert mismatches[0]["fill_comparison_run_id"] == fill_comparison_run_id
    assert mismatches[0]["order_comparison_role"] == "candidate"
    assert mismatches[0]["fill_comparison_role"] == fill_comparison_role

@pytest.mark.parametrize(
    ("stored_version", "stored_run", "stored_role", "expected_version", "expected_run", "expected_role"),
    [
        (True, None, "candidate", 1, None, "candidate"),
        (1, True, "candidate", 1, 1, "candidate"),
        (1, None, "incumbent", 1, None, "incumbent"),
        (1, None, "unknown", 1, None, "unknown"),
        (None, 9, "candidate", None, 9, "candidate"),
    ],
)
def test_order_idempotency_rejects_malformed_model_identity_types(
    stored_version, stored_run, stored_role,
    expected_version, expected_run, expected_role,
):
    order = SimpleNamespace(
        model_version_id=stored_version,
        model_comparison_run_id=stored_run,
        model_comparison_role=stored_role,
    )

    assert not _order_attribution_matches(
        order,
        model_version_id=expected_version,
        comparison_run_id=expected_run,
        comparison_role=expected_role,
    )



@pytest.mark.parametrize(
    ("order_version", "candidate_version"),
    [
        (True, 1),
        (1, True),
        (0, 1),
        (1, 0),
    ],
)
def test_candidate_execution_rejects_non_positive_or_boolean_model_ids(
    order_version, candidate_version,
):
    order = SimpleNamespace(
        model_version_id=order_version,
        model_comparison_run_id=None,
        model_comparison_role="candidate",
        reason="stock-pool-model:1;scheduled rebalance",
    )
    with pytest.raises(ValueError, match="结构化归因缺失"):
        _assert_candidate_order_attribution(order, candidate_version)


@pytest.mark.parametrize(
    ("order_run", "expected_run", "order_version", "expected_version", "role"),
    [
        (True, 1, 42, 42, "candidate"),
        (9, True, 42, 42, "candidate"),
        (9, 9, True, 42, "candidate"),
        (9, 9, 42, True, "candidate"),
        (9, 9, 42, 42, "unknown"),
    ],
)
def test_paired_execution_rejects_malformed_structured_identity(
    order_run, expected_run, order_version, expected_version, role,
):
    order = SimpleNamespace(
        model_version_id=order_version,
        model_comparison_run_id=order_run,
        model_comparison_role=role,
        reason=f"stock-pool-pair:{expected_run}:{role}:{expected_version};scheduled",
    )
    with pytest.raises(ValueError, match="结构化归因缺失"):
        _assert_candidate_order_attribution(
            order, None,
            paired_comparison_run_id=expected_run,
            paired_comparison_role=role,
            paired_model_version_id=expected_version,
        )


@pytest.mark.parametrize(
    ("version_id", "run_id"),
    [
        (2**63, None),
        (1, 2**63),
    ],
)
def test_order_idempotency_rejects_model_identity_outside_database_range(
    version_id, run_id,
):
    order = SimpleNamespace(
        model_version_id=version_id,
        model_comparison_run_id=run_id,
        model_comparison_role="candidate",
    )

    assert not _order_attribution_matches(
        order,
        model_version_id=version_id,
        comparison_run_id=run_id,
        comparison_role="candidate",
    )


@pytest.mark.parametrize(
    ("run_id", "version_id"),
    [
        (2**63, 42),
        (9, 2**63),
    ],
)
def test_paired_execution_rejects_ids_outside_database_range(run_id, version_id):
    order = SimpleNamespace(
        model_version_id=version_id,
        model_comparison_run_id=run_id,
        model_comparison_role="candidate",
        reason=f"stock-pool-pair:{run_id}:candidate:{version_id};scheduled",
    )

    with pytest.raises(ValueError, match="结构化归因缺失"):
        _assert_candidate_order_attribution(
            order, None,
            paired_comparison_run_id=run_id,
            paired_comparison_role="candidate",
            paired_model_version_id=version_id,
        )


@pytest.mark.parametrize("transaction_id", ["bad\ud800id", "line\nbreak", "tab\tvalue", "delete\x7fvalue"])
def test_cash_movement_rejects_invalid_transaction_identifiers_before_database(
    transaction_id, monkeypatch,
):
    from ashare.paper_trading import service

    monkeypatch.setattr(
        service, "SessionLocal",
        lambda: pytest.fail("invalid transaction identifier must be rejected before database access"),
    )
    with pytest.raises(ValueError, match="transaction_id"):
        service.apply_cash_movement("account-a", transaction_id, "deposit", "1.00")


def test_reconcile_rejects_cash_ledger_event_with_wrong_sign(reset_global_test_database):
    account_id = create_account("cash-ledger-sign", "10000")["account_id"]
    with SessionLocal() as session, session.begin():
        opening = session.query(PaperLedgerEntry).filter_by(
            account_id=account_id,
            idempotency_key=f"account-opening:{account_id}",
        ).one()
        # Preserve the account-wide cash sum while corrupting the event meaning.
        opening.event_type = "withdrawal"

    report = reconcile_paper_account(account_id)
    assert report is not None
    invalid = [
        item for item in report["discrepancies"]
        if item["code"] == "cash_ledger_event_sign_invalid"
    ]
    assert len(invalid) == 1
    assert invalid[0]["event_type"] == "withdrawal"
    assert invalid[0]["amount"] == "10000.0000"
