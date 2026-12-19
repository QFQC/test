"""Persistent paper-account query and lifecycle services.

This module never imports a broker adapter or submits real orders. All
mutations use the application's SQLAlchemy transaction boundary.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4

from sqlalchemy import select

from ashare.database import (
    PaperAccount,
    PaperLedgerEntry,
    PaperPosition,
    SessionLocal,
    now_shanghai_naive,
)


_CENT = Decimal("0.0001")


def _money(value) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("资金必须是有效数值")
    try:
        result = Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("资金必须是有效数值") from exc
    if not result.is_finite():
        raise ValueError("资金必须是有限数值")
    return result


def _account_dict(account: PaperAccount) -> dict:
    return {
        "account_id": account.id,
        "name": account.name,
        "currency": account.currency,
        "initial_cash": str(account.initial_cash),
        "cash_balance": str(account.cash_balance),
        "reserved_cash": str(account.reserved_cash),
        "available_cash": str(account.cash_balance - account.reserved_cash),
        "status": account.status,
        "version": account.version,
        "created_at": account.created_at.isoformat(),
        "updated_at": account.updated_at.isoformat(),
    }


def create_account(name: str, initial_cash) -> dict:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
        raise ValueError("账户名称长度必须为 1 至 100 个字符")
    amount = _money(initial_cash)
    if amount <= 0 or amount > Decimal("9999999999999999.9999"):
        raise ValueError("初始资金超出允许范围")
    now = now_shanghai_naive()
    account = PaperAccount(
        id=str(uuid4()),
        name=name.strip(),
        currency="CNY",
        initial_cash=amount,
        cash_balance=amount,
        reserved_cash=Decimal("0"),
        status="active",
        version=1,
        created_at=now,
        updated_at=now,
    )
    opening_entry = PaperLedgerEntry(
        id=str(uuid4()),
        account_id=account.id,
        idempotency_key=f"account-opening:{account.id}",
        event_type="deposit",
        reference_id=account.id,
        amount=amount,
        balance_after=amount,
        created_at=now,
    )
    with SessionLocal() as session:
        with session.begin():
            session.add(account)
            session.add(opening_entry)
            session.flush()
        return _account_dict(account)


def list_accounts(limit: int = 100) -> list[dict]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit 必须在 1 至 500 之间")
    with SessionLocal() as session:
        rows = session.scalars(
            select(PaperAccount).order_by(PaperAccount.created_at.desc(), PaperAccount.id).limit(limit)
        ).all()
        return [_account_dict(item) for item in rows]


def get_account(account_id: str) -> dict | None:
    with SessionLocal() as session:
        account = session.get(PaperAccount, account_id)
        return _account_dict(account) if account is not None else None


def list_positions(account_id: str) -> list[dict] | None:
    with SessionLocal() as session:
        if session.get(PaperAccount, account_id) is None:
            return None
        rows = session.scalars(
            select(PaperPosition)
            .where(PaperPosition.account_id == account_id)
            .order_by(PaperPosition.code)
        ).all()
        return [{
            "code": item.code,
            "quantity": item.quantity,
            "sellable_quantity": item.sellable_quantity,
            "average_cost": str(item.average_cost),
            "version": item.version,
            "updated_at": item.updated_at.isoformat(),
        } for item in rows]


def list_ledger(account_id: str, limit: int = 100) -> list[dict] | None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit 必须在 1 至 500 之间")
    with SessionLocal() as session:
        if session.get(PaperAccount, account_id) is None:
            return None
        rows = session.scalars(
            select(PaperLedgerEntry)
            .where(PaperLedgerEntry.account_id == account_id)
            .order_by(PaperLedgerEntry.created_at.desc(), PaperLedgerEntry.id.desc())
            .limit(limit)
        ).all()
        return [{
            "entry_id": item.id,
            "event_type": item.event_type,
            "reference_id": item.reference_id,
            "amount": str(item.amount),
            "balance_after": str(item.balance_after),
            "created_at": item.created_at.isoformat(),
        } for item in rows]
