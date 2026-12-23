"""Persistent paper-account query and lifecycle services.

This module never imports a broker adapter or submits real orders. All
mutations use the application's SQLAlchemy transaction boundary.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import func, select, text, update

from ashare.database import (
    DailyBar,
    DailyPriceLimit,
    PaperAccount,
    PaperFill,
    PaperLedgerEntry,
    PaperOrder,
    PaperPosition,
    PaperCorporateActionApplication,
    PaperCashDividendApplication,
    PaperDividendTaxLot,
    PaperDividendTaxAllocation,
    PaperRightsIssueSubscription,
    SessionLocal,
    Stock,
    TradeCalendar,
    now_shanghai_naive,
)

from ashare.data.stock_service import normalize_stock_code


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


def _rate_decimal(value, name: str) -> Decimal:
    """Parse a configurable rate without leaking Decimal conversion errors."""
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是有效有限数值")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"{name} 必须是有效有限数值") from exc
    if not result.is_finite():
        raise ValueError(f"{name} 必须是有效有限数值")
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


def create_account(name: str, initial_cash, *, owner_id: str | None = None) -> dict:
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
            if owner_id is not None:
                session.execute(text("""INSERT INTO app_user_paper_accounts(user_id,account_id)
                    VALUES (:user_id,:account_id)"""), {
                    "user_id": owner_id, "account_id": account.id,
                })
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



_ACTIVE_ORDER_STATUSES = ("pending", "partially_filled")
_BUY_COMMISSION_RATE = Decimal("0.0003")
_BUY_MIN_COMMISSION = Decimal("5")
_TRANSFER_FEE_RATE = Decimal("0.00001")


def _order_dict(order: PaperOrder) -> dict:
    return {
        "order_id": order.id,
        "account_id": order.account_id,
        "client_order_id": order.client_order_id,
        "code": order.code,
        "side": order.side,
        "order_type": order.order_type,
        "quantity": order.quantity,
        "limit_price": str(order.limit_price),
        "expires_on": order.expires_on.isoformat() if order.expires_on is not None else None,
        "status": order.status,
        "filled_quantity": order.filled_quantity,
        "remaining_quantity": order.quantity - order.filled_quantity,
        "average_fill_price": str(order.average_fill_price),
        "cumulative_fees": str(order.cumulative_fees),
        "reserved_amount": str(order.reserved_amount),
        "reason": order.reason,
        "reject_reason": order.reject_reason,
        "market_snapshot_id": order.market_snapshot_id,
        "model_version_id": order.model_version_id,
        "model_comparison_run_id": order.model_comparison_run_id,
        "model_comparison_role": order.model_comparison_role,
        "strategy_signal_id": order.strategy_signal_id,
        "version": order.version,
        "created_at": order.created_at.isoformat(),
        "updated_at": order.updated_at.isoformat(),
    }


def _buy_reservation(quantity: int, price: Decimal, slippage_rate=Decimal("0")) -> Decimal:
    gross = Decimal(quantity) * price
    commission = max(gross * _BUY_COMMISSION_RATE, _BUY_MIN_COMMISSION)
    transfer_fee = gross * _TRANSFER_FEE_RATE
    slippage = gross * _rate_decimal(slippage_rate, "滑点费率")
    return (gross + commission + transfer_fee + slippage).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )


def _validate_paired_execution_arguments(run_id, role, model_version_id, *, rollout_candidate_version_id=None, account_id=None) -> bool:
    supplied = (run_id is not None, role is not None, model_version_id is not None)
    if not any(supplied):
        return False
    if account_id is None:
        raise ValueError("paired comparison 执行必须使用专用账户")
    if not all(supplied) or rollout_candidate_version_id is not None:
        raise ValueError("paired comparison 执行必须提供完整 run/role/model 身份且不能混用普通候选授权")
    if (isinstance(run_id, bool) or not isinstance(run_id, int)
            or run_id <= 0 or run_id > 2**63 - 1):
        raise ValueError("paired_comparison_run_id 无效")
    if role not in {"candidate", "incumbent"}:
        raise ValueError("paired_comparison_role 无效")
    if (isinstance(model_version_id, bool) or not isinstance(model_version_id, int)
            or model_version_id <= 0 or model_version_id > 2**63 - 1):
        raise ValueError("paired_model_version_id 无效")
    return True


def _assert_rollout_manual_mutation_scope(
    session, account_id: str, rollout_candidate_version_id: int | None,
    *, paired_comparison_run_id: int | None = None,
    paired_comparison_role: str | None = None,
    paired_model_version_id: int | None = None,
) -> None:
    if rollout_candidate_version_id is not None and (
        isinstance(rollout_candidate_version_id, bool)
        or not isinstance(rollout_candidate_version_id, int)
        or rollout_candidate_version_id <= 0
        or rollout_candidate_version_id > 2**63 - 1
    ):
        raise ValueError("rollout_candidate_version_id 无效")
    paired_context = _validate_paired_execution_arguments(
        paired_comparison_run_id, paired_comparison_role, paired_model_version_id,
        rollout_candidate_version_id=rollout_candidate_version_id, account_id=account_id,
    )
    if session.get_bind().dialect.name != "mysql":
        if rollout_candidate_version_id is not None or paired_context:
            raise ValueError("候选/paired 灰度订单仅允许在已迁移的 MySQL 环境中创建")
        return
    paired_binding = session.execute(text("""
        SELECT comparison_run_id,role,model_version_id,owner_id,pool_id,horizon_days
        FROM ml_stock_pool_paired_comparison_accounts
        WHERE account_id=:account FOR UPDATE
    """), {"account": account_id}).mappings().one_or_none()
    if paired_binding is not None:
        if not paired_context:
            raise ValueError("paired comparison 账户禁止人工或普通模拟交易操作")
        if (int(paired_binding["comparison_run_id"]) != paired_comparison_run_id
                or paired_binding["role"] != paired_comparison_role
                or int(paired_binding["model_version_id"]) != paired_model_version_id):
            raise ValueError("paired comparison 账户与执行器 run/role/model 身份不匹配")
        run = session.execute(text("""
            SELECT r.owner_id,r.pool_id,r.horizon_days,r.candidate_version_id,
                   r.incumbent_version_id,r.status,l.rollout_state,
                   l.candidate_version_id AS lifecycle_candidate_version_id,
                   l.champion_version_id,l.previous_version_id,
                   CASE WHEN EXISTS (
                     SELECT 1 FROM ml_stock_pool_model_audit promoted
                     WHERE promoted.owner_id=l.owner_id AND promoted.pool_id=l.pool_id
                       AND promoted.horizon_days=l.horizon_days
                       AND promoted.action='promoted'
                       AND promoted.to_version_id=l.champion_version_id
                   ) THEN 1 ELSE 0 END AS promotion_exists,
                   CASE WHEN EXISTS (
                     SELECT 1 FROM ml_stock_pool_model_audit done
                     WHERE done.owner_id=l.owner_id AND done.pool_id=l.pool_id
                       AND done.horizon_days=l.horizon_days
                       AND done.action='promotion_observation_done'
                       AND done.to_version_id=l.champion_version_id
                   ) THEN 1 ELSE 0 END AS observation_done
            FROM ml_stock_pool_paired_comparison_runs r
            JOIN ml_stock_pool_model_lifecycle l
              ON l.owner_id=r.owner_id AND l.pool_id=r.pool_id
             AND l.horizon_days=r.horizon_days
            WHERE r.id=:run FOR UPDATE
        """), {"run": paired_comparison_run_id}).mappings().one_or_none()
        if run is None:
            raise ValueError("paired comparison run 不存在，拒绝账户操作")
        if (str(run["owner_id"]) != str(paired_binding["owner_id"])
                or run["pool_id"] != paired_binding["pool_id"]
                or int(run["horizon_days"]) != int(paired_binding["horizon_days"])
                or run["status"] not in {"preparing", "running"}):
            raise ValueError("paired comparison run 状态或 owner/pool/horizon 身份无效")
        expected_version = run["candidate_version_id"] if paired_comparison_role == "candidate" else run["incumbent_version_id"]
        if int(expected_version) != paired_model_version_id:
            raise ValueError("paired comparison 执行模型版本与 run 不匹配")
        shadow_valid = (
            run["rollout_state"] == "shadow"
            and int(run["lifecycle_candidate_version_id"] or 0) == int(run["candidate_version_id"])
            and int(run["champion_version_id"] or 0) == int(run["incumbent_version_id"])
        )
        promoted_observation_valid = (
            run["rollout_state"] == "active"
            and int(run["champion_version_id"] or 0) == int(run["candidate_version_id"])
            and int(run["previous_version_id"] or 0) == int(run["incumbent_version_id"])
            and int(run["promotion_exists"] or 0) == 1
            and int(run["observation_done"] or 0) == 0
        )
        if not (shadow_valid or promoted_observation_valid):
            raise ValueError("paired comparison 生命周期已结束或版本指针变化，拒绝执行")
        return
    if paired_context:
        raise ValueError("paired comparison 执行账户未绑定到指定 run，拒绝操作")
    bound_candidate = session.execute(text("""
        SELECT COALESCE(candidate_version_id,0)
        FROM ml_stock_pool_rollout_accounts
        WHERE account_id=:account FOR UPDATE
    """), {"account": account_id}).scalar_one_or_none()
    if bound_candidate == 0:
        raise ValueError("灰度模拟账户缺少候选版本绑定，已安全锁定，禁止操作")
    if bound_candidate is None and rollout_candidate_version_id is not None:
        raise ValueError("候选模型与模拟账户灰度绑定不匹配")
    active_candidate = None
    if bound_candidate is not None:
        active_candidate = session.execute(text("""
            SELECT CASE
              WHEN l.rollout_state='shadow' AND l.candidate_version_id=b.candidate_version_id
                THEN l.candidate_version_id
              WHEN l.rollout_state='active' AND l.champion_version_id=b.candidate_version_id
                AND EXISTS (SELECT 1 FROM ml_stock_pool_model_audit promoted
                  WHERE promoted.owner_id=l.owner_id AND promoted.pool_id=l.pool_id
                    AND promoted.horizon_days=l.horizon_days
                    AND promoted.action='promoted' AND promoted.to_version_id=l.champion_version_id)
                AND NOT EXISTS (SELECT 1 FROM ml_stock_pool_model_audit done
                  WHERE done.owner_id=l.owner_id AND done.pool_id=l.pool_id
                    AND done.horizon_days=l.horizon_days
                    AND done.action='promotion_observation_done' AND done.to_version_id=l.champion_version_id)
                THEN l.champion_version_id ELSE NULL END
            FROM ml_stock_pool_rollout_accounts b
            JOIN ml_stock_pool_model_lifecycle l
              ON l.owner_id=b.owner_id AND l.pool_id=b.pool_id AND l.horizon_days=b.horizon_days
            WHERE b.account_id=:account AND b.candidate_version_id=:candidate
              AND ((l.rollout_state='shadow' AND l.candidate_version_id=b.candidate_version_id)
                OR (l.rollout_state='active' AND l.champion_version_id=b.candidate_version_id
                  AND EXISTS (SELECT 1 FROM ml_stock_pool_model_audit promoted
                    WHERE promoted.owner_id=l.owner_id AND promoted.pool_id=l.pool_id
                      AND promoted.horizon_days=l.horizon_days
                      AND promoted.action='promoted' AND promoted.to_version_id=l.champion_version_id)
                  AND NOT EXISTS (SELECT 1 FROM ml_stock_pool_model_audit done
                    WHERE done.owner_id=l.owner_id AND done.pool_id=l.pool_id
                      AND done.horizon_days=l.horizon_days
                      AND done.action='promotion_observation_done' AND done.to_version_id=l.champion_version_id)))
            FOR UPDATE
        """), {"account": account_id, "candidate": int(bound_candidate)}).scalar_one_or_none()
        if active_candidate is None:
            if rollout_candidate_version_id is None:
                raise ValueError("灰度专用模拟账户已结束或不处于活动灰度，禁止人工或普通交易")
            raise ValueError("候选模型与模拟账户灰度绑定不匹配")
        if rollout_candidate_version_id != int(active_candidate):
            raise ValueError("该模拟账户已绑定其他灰度候选，禁止手动或跨候选操作")

def _order_attribution_matches(
    order, *, model_version_id: int | None,
    comparison_run_id: int | None, comparison_role: str | None,
) -> bool:
    """Compare a complete, well-typed immutable model identity for idempotency."""
    expected = (model_version_id, comparison_run_id, comparison_role)
    actual = (
        order.model_version_id,
        order.model_comparison_run_id,
        order.model_comparison_role,
    )
    for version_id, run_id, role in (expected, actual):
        if version_id is None:
            if run_id is not None or role is not None:
                return False
            continue
        if (isinstance(version_id, bool) or not isinstance(version_id, int)
                or version_id <= 0 or version_id > 2**63 - 1
                or role not in {"candidate", "incumbent"}):
            return False
        if run_id is not None and (
            isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0 or run_id > 2**63 - 1
        ):
            return False
        if run_id is None and role != "candidate":
            return False
    return actual == expected


def _assert_candidate_order_attribution(
    order, rollout_candidate_version_id: int | None, *,
    paired_comparison_run_id: int | None = None,
    paired_comparison_role: str | None = None,
    paired_model_version_id: int | None = None,
) -> None:
    def valid_id(value) -> bool:
        return (
            isinstance(value, int) and not isinstance(value, bool)
            and 0 < value <= 2**63 - 1
        )

    if paired_comparison_run_id is not None:
        if (
            not valid_id(paired_comparison_run_id)
            or not valid_id(paired_model_version_id)
            or paired_comparison_role not in {"candidate", "incumbent"}
            or not valid_id(order.model_comparison_run_id)
            or not valid_id(order.model_version_id)
            or order.model_comparison_run_id != paired_comparison_run_id
            or order.model_comparison_role != paired_comparison_role
            or order.model_version_id != paired_model_version_id
        ):
            raise ValueError("paired comparison 账户存在结构化归因缺失/不匹配订单，拒绝专用执行")
        expected = f"stock-pool-pair:{paired_comparison_run_id}:{paired_comparison_role}:{paired_model_version_id};"
        if not isinstance(order.reason, str) or not order.reason.startswith(expected):
            raise ValueError("paired comparison 订单说明与结构化归因不一致")
    elif rollout_candidate_version_id is not None:
        if (
            not valid_id(rollout_candidate_version_id)
            or not valid_id(order.model_version_id)
            or order.model_version_id != rollout_candidate_version_id
            or order.model_comparison_run_id is not None
            or order.model_comparison_role != "candidate"
        ):
            raise ValueError("候选模拟账户存在结构化归因缺失/不匹配订单，拒绝候选执行")
        if not isinstance(order.reason, str) or not order.reason.startswith(
            f"stock-pool-model:{rollout_candidate_version_id};"
        ):
            raise ValueError("候选模拟账户订单说明与结构化归因不一致")


def submit_limit_order(
    account_id: str,
    client_order_id: str,
    code: str,
    side: str,
    quantity: int,
    limit_price,
    reason: str = "",
    expires_on: date | None = None,
    slippage_rate=Decimal("0"),
    rollout_candidate_version_id: int | None = None,
    paired_comparison_run_id: int | None = None,
    paired_comparison_role: str | None = None,
    paired_model_version_id: int | None = None,
    strategy_signal_id: str | None = None,
    strategy_signal_owner_id: str | None = None,
) -> dict:
    """Create a simulation-only limit order and reserve its buying power."""
    if not isinstance(client_order_id, str) or not client_order_id.strip() or len(client_order_id.strip()) > 128:
        raise ValueError("client_order_id 必须为 1 至 128 个字符")
    if side not in ("buy", "sell"):
        raise ValueError("side 仅支持 buy/sell")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 0 < quantity <= 2**31 - 1:
        raise ValueError("quantity 必须是正整数")
    price = _money(limit_price)
    if price <= 0 or price > Decimal("9999999.9999"):
        raise ValueError("limit_price 超出允许范围")
    if not isinstance(reason, str) or len(reason) > 2000:
        raise ValueError("reason 必须是字符串且不超过 2000 字符")
    paired_context = _validate_paired_execution_arguments(
        paired_comparison_run_id, paired_comparison_role, paired_model_version_id,
        rollout_candidate_version_id=rollout_candidate_version_id, account_id=account_id,
    )
    expected_model_version_id = paired_model_version_id if paired_context else rollout_candidate_version_id
    expected_comparison_run_id = paired_comparison_run_id if paired_context else None
    expected_comparison_role = (
        paired_comparison_role if paired_context
        else "candidate" if rollout_candidate_version_id is not None else None
    )
    if paired_context:
        expected_tag = f"stock-pool-pair:{paired_comparison_run_id}:{paired_comparison_role}:{paired_model_version_id};"
        if not reason.strip().startswith(expected_tag):
            raise ValueError("paired comparison 订单必须携带精确 run/role/model 归因标记")
    elif (rollout_candidate_version_id is not None
          and not reason.strip().startswith(f"stock-pool-model:{rollout_candidate_version_id};")):
        raise ValueError("候选模型订单必须携带精确候选版本归因标记")
    if expires_on is not None and type(expires_on) is not date:
        raise ValueError("expires_on 必须是纯 date 或 None")
    try:
        normalized_code = normalize_stock_code(code)
    except (TypeError, ValueError) as exc:
        raise ValueError("证券代码格式无效") from exc
    if side == "buy" and quantity % 100:
        raise ValueError("A 股买入数量必须为 100 股的整数倍")

    slippage = _rate_decimal(slippage_rate, "滑点费率")
    if slippage < 0 or slippage > Decimal("0.1"):
        raise ValueError("滑点费率必须在 0 到 0.1 之间")
    reserve = _buy_reservation(quantity, price, slippage) if side == "buy" else Decimal("0")
    now = now_shanghai_naive()
    with SessionLocal() as session:
        with session.begin():
            existing = session.scalar(select(PaperOrder).where(
                PaperOrder.account_id == account_id,
                PaperOrder.client_order_id == client_order_id.strip(),
            ))
            if existing is not None:
                same = (
                    existing.code == normalized_code
                    and existing.side == side
                    and existing.quantity == quantity
                    and existing.limit_price == price
                    and existing.order_type == "limit"
                    and existing.reason == reason.strip()
                    and existing.expires_on == expires_on
                    and existing.strategy_signal_id == strategy_signal_id
                    and _order_attribution_matches(
                        existing, model_version_id=expected_model_version_id,
                        comparison_run_id=expected_comparison_run_id,
                        comparison_role=expected_comparison_role,
                    )
                )
                if not same:
                    raise ValueError("client_order_id 已用于不同订单参数")
                return _order_dict(existing)

            if expires_on is not None and expires_on <= now.date():
                raise ValueError("expires_on 必须晚于订单提交日期")

            account = session.execute(
                select(PaperAccount).where(PaperAccount.id == account_id).with_for_update()
            ).scalar_one_or_none()
            if account is None:
                raise LookupError("模拟账户不存在")
            if account.status != "active":
                raise ValueError("模拟账户不可用")

            linked_signal = None
            if strategy_signal_id is not None:
                if (not isinstance(strategy_signal_id, str)
                        or not strategy_signal_id.strip()
                        or len(strategy_signal_id) != 36
                        or not isinstance(strategy_signal_owner_id, str)
                        or not strategy_signal_owner_id.strip()):
                    raise ValueError("策略信号关联参数无效")
                linked_signal = session.execute(text("""
                    SELECT s.signal_id,s.owner_id,s.strategy_key,s.strategy_definition_id,
                           s.strategy_version_number,s.config_sha256,s.signal_date,
                           s.execute_date,s.code,s.action
                    FROM paper_strategy_signals s
                    WHERE s.signal_id=:signal_id AND s.owner_id=:owner_id
                    FOR UPDATE
                """), {
                    "signal_id": strategy_signal_id,
                    "owner_id": strategy_signal_owner_id,
                }).mappings().one_or_none()
                if linked_signal is None:
                    raise LookupError("策略信号不存在或无权访问")
                account_owner = session.execute(text("""
                    SELECT 1 FROM app_user_paper_accounts
                    WHERE user_id=:owner_id AND account_id=:account_id
                """), {
                    "owner_id": strategy_signal_owner_id,
                    "account_id": account_id,
                }).scalar_one_or_none()
                if account_owner is None:
                    raise LookupError("策略信号与模拟账户不属于同一用户")
                if (linked_signal["code"] != normalized_code
                        or linked_signal["action"] != side):
                    raise ValueError("订单证券或方向与已保存策略信号不一致")
                if linked_signal["execute_date"] is None or linked_signal["execute_date"] > now.date():
                    raise ValueError("策略信号尚未到达执行日期")

            # The first idempotency lookup is a fast path. A concurrent
            # submitter may have committed while this transaction waited for
            # the account row lock, so perform a locking/current read before
            # reserving cash or inventory. This turns the race into a replay
            # instead of leaking a unique-constraint error to the caller.
            concurrent_existing = session.scalar(select(PaperOrder).where(
                PaperOrder.account_id == account_id,
                PaperOrder.client_order_id == client_order_id.strip(),
            ).with_for_update())
            if concurrent_existing is not None:
                same = (
                    concurrent_existing.code == normalized_code
                    and concurrent_existing.side == side
                    and concurrent_existing.quantity == quantity
                    and concurrent_existing.limit_price == price
                    and concurrent_existing.order_type == "limit"
                    and concurrent_existing.reason == reason.strip()
                    and concurrent_existing.expires_on == expires_on
                    and concurrent_existing.strategy_signal_id == strategy_signal_id
                    and _order_attribution_matches(
                        concurrent_existing, model_version_id=expected_model_version_id,
                        comparison_run_id=expected_comparison_run_id,
                        comparison_role=expected_comparison_role,
                    )
                )
                if not same:
                    raise ValueError("client_order_id 已用于不同订单参数")
                return _order_dict(concurrent_existing)

            _assert_rollout_manual_mutation_scope(
                session, account_id, rollout_candidate_version_id,
                paired_comparison_run_id=paired_comparison_run_id,
                paired_comparison_role=paired_comparison_role,
                paired_model_version_id=paired_model_version_id,
            )

            # Atomic account-version compare-and-swap serializes reservations
            # across simultaneous submissions and cancellations.
            changed = session.execute(update(PaperAccount).where(
                PaperAccount.id == account_id,
                PaperAccount.version == account.version,
                PaperAccount.status == "active",
            ).values(
                version=PaperAccount.version + 1,
                updated_at=now,
            ).execution_options(synchronize_session=False))
            if changed.rowcount != 1:
                raise ValueError("账户状态已变化，请重试订单")
            account.version += 1
            account.updated_at = now

            stock = session.get(Stock, normalized_code)
            if stock is None or stock.listing_status == "delisted":
                raise ValueError("证券不存在或已退市")

            if side == "buy":
                if account.cash_balance - account.reserved_cash < reserve:
                    raise ValueError("可用资金不足，无法预留买入资金")
                account.reserved_cash += reserve
            else:
                position = session.get(PaperPosition, (account_id, normalized_code))
                if position is None:
                    raise ValueError("卖出持仓不存在")
                reserved_quantity = session.scalar(select(func.coalesce(
                    func.sum(PaperOrder.quantity - PaperOrder.filled_quantity), 0
                )).where(
                    PaperOrder.account_id == account_id,
                    PaperOrder.code == normalized_code,
                    PaperOrder.side == "sell",
                    PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES),
                )) or 0
                available = position.sellable_quantity - int(reserved_quantity)
                if quantity > available:
                    raise ValueError("可卖数量不足（已扣除其他活动卖单预留）")
                if quantity != available and quantity % 100:
                    raise ValueError("卖出零股仅允许一次性卖出全部剩余可卖股份")

            order = PaperOrder(
                id=str(uuid4()),
                account_id=account_id,
                client_order_id=client_order_id.strip(),
                code=normalized_code,
                side=side,
                order_type="limit",
                quantity=quantity,
                limit_price=price,
                expires_on=expires_on,
                status="pending",
                filled_quantity=0,
                average_fill_price=Decimal("0"),
                cumulative_fees=Decimal("0"),
                reserved_amount=reserve,
                reason=reason.strip(),
                model_version_id=(
                    paired_model_version_id if paired_context
                    else rollout_candidate_version_id
                ),
                model_comparison_run_id=(
                    paired_comparison_run_id if paired_context else None
                ),
                model_comparison_role=(
                    paired_comparison_role if paired_context
                    else "candidate" if rollout_candidate_version_id is not None
                    else None
                ),
                strategy_signal_id=(linked_signal["signal_id"] if linked_signal is not None else None),
                version=1,
                created_at=now,
                updated_at=now,
            )
            session.add(order)
            if side == "buy":
                session.add(PaperLedgerEntry(
                    id=str(uuid4()),
                    account_id=account_id,
                    idempotency_key=f"order-reserve:{order.id}",
                    event_type="buy_reservation",
                    reference_id=order.id,
                    amount=-reserve,
                    balance_after=account.cash_balance,
                    created_at=now,
                ))
            session.flush()
            return _order_dict(order)


def list_orders(account_id: str, limit: int = 100) -> list[dict] | None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit 必须在 1 至 500 之间")
    with SessionLocal() as session:
        if session.get(PaperAccount, account_id) is None:
            return None
        rows = session.scalars(select(PaperOrder).where(
            PaperOrder.account_id == account_id
        ).order_by(PaperOrder.created_at.desc(), PaperOrder.id.desc()).limit(limit)).all()
        return [_order_dict(item) for item in rows]


def get_order(order_id: str) -> dict | None:
    with SessionLocal() as session:
        order = session.get(PaperOrder, order_id)
        return _order_dict(order) if order is not None else None


def list_fills(account_id: str, order_id: str | None = None, limit: int = 100) -> list[dict] | None:
    """List immutable fills for a paper account, optionally scoped to one order."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit 必须在 1 至 500 之间")
    with SessionLocal() as session:
        if session.get(PaperAccount, account_id) is None:
            return None
        statement = select(PaperFill).where(PaperFill.account_id == account_id)
        if order_id is not None:
            statement = statement.where(PaperFill.order_id == order_id)
        rows = session.scalars(
            statement.order_by(PaperFill.trade_date.desc(), PaperFill.created_at.desc(), PaperFill.id.desc()).limit(limit)
        ).all()
        return [{
            "fill_id": item.id,
            "order_id": item.order_id,
            "code": item.code,
            "side": item.side,
            "trade_date": item.trade_date.isoformat(),
            "quantity": item.quantity,
            "price": str(item.price),
            "gross_amount": str(item.gross_amount),
            "commission": str(item.commission),
            "stamp_duty": str(item.stamp_duty),
            "transfer_fee": str(item.transfer_fee),
            "slippage": str(item.slippage),
            "net_cash_change": str(item.net_cash_change),
            "market_snapshot_id": item.market_snapshot_id,
            "model_version_id": item.model_version_id,
            "model_comparison_run_id": item.model_comparison_run_id,
            "model_comparison_role": item.model_comparison_role,
            "strategy_signal_id": item.strategy_signal_id,
            "created_at": item.created_at.isoformat(),
        } for item in rows]



def _assert_paired_cancel_scope(
    session,
    account_id: str,
    *,
    paired_comparison_run_id: int | None = None,
    paired_comparison_role: str | None = None,
    paired_model_version_id: int | None = None,
    allow_ended_cleanup: bool = False,
) -> None:
    if not isinstance(allow_ended_cleanup, bool):
        raise ValueError("paired cleanup authorization flag 无效")
    if session.get_bind().dialect.name != "mysql":
        if (paired_comparison_run_id is not None or paired_comparison_role is not None
                or paired_model_version_id is not None or allow_ended_cleanup):
            raise ValueError("paired comparison 撤单仅允许在 MySQL 中执行")
        return
    paired_context = _validate_paired_execution_arguments(
        paired_comparison_run_id, paired_comparison_role, paired_model_version_id,
        account_id=account_id,
    )
    supplied = (
        paired_comparison_run_id is not None,
        paired_comparison_role is not None,
        paired_model_version_id is not None,
    )
    binding = session.execute(text("""
        SELECT comparison_run_id,role,model_version_id
        FROM ml_stock_pool_paired_comparison_accounts
        WHERE account_id=:account
        FOR UPDATE
    """), {"account": account_id}).mappings().one_or_none()
    if binding is None:
        if any(supplied) or allow_ended_cleanup:
            raise ValueError("paired cancel context does not match a paired account")
        return
    if not paired_context or not all(supplied):
        raise ValueError("paired comparison 账户禁止人工修改订单状态")
    if (int(binding["comparison_run_id"]) != paired_comparison_run_id
            or binding["role"] != paired_comparison_role
            or int(binding["model_version_id"]) != paired_model_version_id):
        raise ValueError("paired comparison 撤单 run/role/model 身份不匹配")
    if not allow_ended_cleanup:
        _assert_rollout_manual_mutation_scope(
            session, account_id, None,
            paired_comparison_run_id=paired_comparison_run_id,
            paired_comparison_role=paired_comparison_role,
            paired_model_version_id=paired_model_version_id,
        )

def cancel_order(
    order_id: str,
    *,
    paired_comparison_run_id: int | None = None,
    paired_comparison_role: str | None = None,
    paired_model_version_id: int | None = None,
    allow_ended_paired_cleanup: bool = False,
) -> dict | None:
    now = now_shanghai_naive()
    with SessionLocal() as session:
        with session.begin():
            # Match the executor's lock order (account -> paired binding/lifecycle
            # -> order). Reading the order first is non-locking and only supplies
            # the immutable account key needed to acquire the account lock.
            order = session.get(PaperOrder, order_id)
            if order is None:
                return None
            if order.status not in _ACTIVE_ORDER_STATUSES:
                return _order_dict(order)
            order_account_id = order.account_id
            account = session.scalars(
                select(PaperAccount).where(
                    PaperAccount.id == order_account_id
                ).with_for_update()
            ).one_or_none()
            if account is None:
                raise ValueError("模拟账户不存在，拒绝撤销订单")
            _assert_paired_cancel_scope(
                session, account.id,
                paired_comparison_run_id=paired_comparison_run_id,
                paired_comparison_role=paired_comparison_role,
                paired_model_version_id=paired_model_version_id,
                allow_ended_cleanup=allow_ended_paired_cleanup,
            )
            # Re-read and lock the order only after the account/scope locks.
            # A concurrent fill or cancellation may have completed meanwhile.
            order = session.scalars(
                select(PaperOrder).where(
                    PaperOrder.id == order_id
                ).with_for_update().execution_options(populate_existing=True)
            ).one_or_none()
            if order is None:
                return None
            if order.account_id != order_account_id:
                raise ValueError("订单所属账户已变化，拒绝撤销")
            if order.status not in _ACTIVE_ORDER_STATUSES:
                return _order_dict(order)
            order_changed = session.execute(update(PaperOrder).where(
                PaperOrder.id == order.id,
                PaperOrder.version == order.version,
                PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES),
            ).values(
                version=PaperOrder.version + 1,
                updated_at=now,
            ).execution_options(synchronize_session=False))
            # Cancellation is risk-reducing and remains permitted for a
            # disabled account so rollout cleanup can release stale reservations.
            changed = session.execute(update(PaperAccount).where(
                PaperAccount.id == account.id,
                PaperAccount.version == account.version,
            ).values(
                version=PaperAccount.version + 1,
                updated_at=now,
            ).execution_options(synchronize_session=False))
            if order_changed.rowcount != 1 or changed.rowcount != 1:
                raise ValueError("订单或账户状态已变化，请重试撤单")
            account.version += 1
            account.updated_at = now

            if order.side == "buy":
                release = order.reserved_amount
                if release < 0 or account.reserved_cash < release:
                    raise ValueError("资金预留账务不一致，拒绝撤单")
                account.reserved_cash -= release
                if release:
                    session.add(PaperLedgerEntry(
                        id=str(uuid4()),
                        account_id=account.id,
                        idempotency_key=f"order-release:{order.id}",
                        event_type="reservation_release",
                        reference_id=order.id,
                        amount=release,
                        balance_after=account.cash_balance,
                        created_at=now,
                    ))
            order.reserved_amount = Decimal("0")
            order.status = "cancelled"
            order.reject_reason = None
            order.version += 1
            order.updated_at = now
            session.flush()
            return _order_dict(order)




def reject_order(order_id: str, reason: str) -> dict | None:
    """Reject an active paper order and release only its remaining reservation."""
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise ValueError("reject reason 必须为 1 至 2000 个非空字符")
    now = now_shanghai_naive()
    with SessionLocal() as session:
        with session.begin():
            order = session.get(PaperOrder, order_id)
            if order is None:
                return None
            if order.status not in _ACTIVE_ORDER_STATUSES:
                return _order_dict(order)
            account = session.get(PaperAccount, order.account_id)
            if account is None:
                raise ValueError("模拟账户不存在，拒绝变更订单状态")
            _assert_paired_cancel_scope(session, account.id)
            order_claim = session.execute(update(PaperOrder).where(
                PaperOrder.id == order.id,
                PaperOrder.version == order.version,
                PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES),
            ).values(
                version=PaperOrder.version + 1,
                updated_at=now,
            ).execution_options(synchronize_session=False))
            account_claim = session.execute(update(PaperAccount).where(
                PaperAccount.id == account.id,
                PaperAccount.version == account.version,
                PaperAccount.status == "active",
            ).values(
                version=PaperAccount.version + 1,
                updated_at=now,
            ).execution_options(synchronize_session=False))
            if order_claim.rowcount != 1 or account_claim.rowcount != 1:
                raise ValueError("订单或账户状态已变化，请重试拒单")
            release = order.reserved_amount if order.side == "buy" else Decimal("0")
            if release < 0 or account.reserved_cash < release:
                raise ValueError("资金预留账务不一致，拒绝拒单")
            account.version += 1
            account.updated_at = now
            if release:
                account.reserved_cash -= release
                session.add(PaperLedgerEntry(
                    id=str(uuid4()),
                    account_id=account.id,
                    idempotency_key=f"order-reject-release:{order.id}",
                    event_type="reservation_release",
                    reference_id=order.id,
                    amount=release,
                    balance_after=account.cash_balance,
                    created_at=now,
                ))
            order.reserved_amount = Decimal("0")
            order.status = "rejected"
            order.reject_reason = reason.strip()
            order.version += 1
            order.updated_at = now
            session.flush()
            return _order_dict(order)


def load_paper_market_snapshot(
    code: str,
    trade_date,
    *,
    bar_source: str,
    limit_source: str,
) -> dict | None:
    """Load a completed, unadjusted bar and matching historical limit snapshot.

    Returns None when either side is missing. It deliberately does not fall
    back to adjusted bars, today's security status, or inferred price limits.
    """
    from datetime import date

    if not isinstance(code, str) or len(code) != 8 or code[:2] not in {"sh", "sz", "bj"} or not code[2:].isdigit():
        raise ValueError("证券代码必须是 sh/sz 加六位数字")
    if type(trade_date) is not date:
        raise ValueError("trade_date 必须是纯 date")
    if not isinstance(bar_source, str) or not bar_source.strip() or not isinstance(limit_source, str) or not limit_source.strip():
        raise ValueError("必须显式指定行情和涨跌停数据来源")

    with SessionLocal() as session:
        bar = session.scalar(select(DailyBar).where(
            DailyBar.code == code,
            DailyBar.trade_date == trade_date,
            DailyBar.source == bar_source.strip(),
            DailyBar.adjust_type == "none",
        ))
        limit = session.scalar(select(DailyPriceLimit).where(
            DailyPriceLimit.code == code,
            DailyPriceLimit.trade_date == trade_date,
            DailyPriceLimit.source == limit_source.strip(),
        ))
        if bar is None or limit is None:
            return None
        return {
            "code": code,
            "trade_date": trade_date,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume,
            "source": bar.source,
            "adjust_type": bar.adjust_type,
            "quality_status": bar.quality_status,
            "security_status": limit.security_status,
            "upper_limit": str(limit.upper_limit),
            "lower_limit": str(limit.lower_limit),
            "price_limit_source": limit.source,
        }


def evaluate_daily_limit_fill(
    order,
    bar: dict,
    trade_date,
    *,
    max_participation_rate=Decimal("0.05"),
    lot_size: int = 100,
) -> dict | None:
    """Evaluate a limit order against one completed, validated unadjusted daily bar.

    This is a deterministic daily-bar approximation, not an intraday execution
    guarantee. The caller must obtain the bar and price limits from trusted
    persisted market data; caller-supplied prices are deliberately unsupported.
    """
    from datetime import date

    if not isinstance(order, dict) or not isinstance(bar, dict):
        raise ValueError("订单和行情快照必须是对象")
    if type(trade_date) is not date:
        raise ValueError("撮合日期必须是纯 date")
    if isinstance(lot_size, bool) or not isinstance(lot_size, int) or lot_size <= 0:
        raise ValueError("lot_size 必须是正整数")
    try:
        participation = Decimal(str(max_participation_rate))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("成交量参与率无效") from exc
    if not participation.is_finite() or not Decimal("0") < participation <= Decimal("1"):
        raise ValueError("成交量参与率必须在 0 到 1 之间")

    required_order = {"side", "quantity", "filled_quantity", "limit_price", "created_at"}
    if not required_order.issubset(order):
        raise ValueError("订单缺少撮合必需字段")
    if order.get("order_type") != "limit" or order["side"] not in ("buy", "sell"):
        raise ValueError("仅支持有效限价订单")
    quantity, filled = order["quantity"], order["filled_quantity"]
    if (isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0
            or isinstance(filled, bool) or not isinstance(filled, int)
            or not 0 <= filled < quantity):
        raise ValueError("订单数量或已成交数量无效")
    created_at = order["created_at"]
    if not hasattr(created_at, "date") or trade_date <= created_at.date():
        raise ValueError("模拟订单只能使用创建日之后的完整交易日行情")
    limit_price = _money(order["limit_price"])
    if limit_price <= 0:
        raise ValueError("限价必须为正数")

    if bar.get("quality_status") != "passed" or bar.get("adjust_type") != "none":
        raise ValueError("仅允许质量检查通过的未复权日线行情")
    security_status = bar.get("security_status")
    if security_status not in {"active", "no_limit"}:
        return None
    no_limit = security_status == "no_limit"
    if bar.get("source") in (None, "", "unknown"):
        raise ValueError("行情来源未验证")
    try:
        open_price = _money(bar["open"])
        high = _money(bar["high"])
        low = _money(bar["low"])
        volume = Decimal(str(bar["volume"]))
        if no_limit:
            upper = lower = None
        else:
            upper = _money(bar["upper_limit"])
            lower = _money(bar["lower_limit"])
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError("行情缺少有效 OHLC、成交量或必要涨跌停数据") from exc
    try:
        close_price = _money(bar["close"])
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError("行情缺少有效收盘价") from exc
    if no_limit:
        if (not volume.is_finite() or volume <= 0
                or min(open_price, high, low, close_price) <= 0
                or not low <= open_price <= high
                or not low <= close_price <= high):
            raise ValueError("无涨跌幅限制行情 OHLC 或成交量无效")
    elif (not volume.is_finite() or volume <= 0
            or min(open_price, high, low, close_price, lower, upper) <= 0
            or not low <= open_price <= high
            or not low <= close_price <= high or lower > upper
            or low < lower - Decimal("0.005") or high > upper + Decimal("0.005")):
        raise ValueError("行情 OHLC、成交量或涨跌停区间不一致")

    if order["side"] == "buy":
        if not no_limit and high == low == upper:
            return None
        if open_price <= limit_price:
            price = open_price
        elif low <= limit_price:
            price = limit_price
        else:
            return None
    else:
        if not no_limit and high == low == lower:
            return None
        if open_price >= limit_price:
            price = open_price
        elif high >= limit_price:
            price = limit_price
        else:
            return None

    capacity = int(volume * participation)
    capacity = capacity // lot_size * lot_size
    remaining = quantity - filled
    fill_quantity = min(remaining, capacity)
    if fill_quantity < lot_size and remaining >= lot_size:
        return None
    if fill_quantity <= 0:
        return None
    return {
        "trade_date": trade_date.isoformat(),
        "quantity": fill_quantity,
        "price": str(price),
        "gross_amount": str(_money(price * fill_quantity)),
        "execution_policy": "daily_bar_no_limit_v1" if no_limit else "daily_bar_limit_v1",
    }





def _active_shadow_rollout_account_ids(session) -> set[str]:
    """Exclude all rollout and paired accounts from the global paper executor."""
    if session.get_bind().dialect.name != "mysql":
        return set()
    return set(session.execute(text("""
        SELECT b.account_id
        FROM ml_stock_pool_rollout_accounts b
        LEFT JOIN ml_stock_pool_model_lifecycle l
          ON l.owner_id=b.owner_id AND l.pool_id=b.pool_id
         AND l.horizon_days=b.horizon_days
        WHERE b.candidate_version_id IS NULL
           OR (l.rollout_state='shadow'
               AND l.candidate_version_id=b.candidate_version_id)
           OR (l.rollout_state='active'
               AND l.champion_version_id=b.candidate_version_id
               AND EXISTS (
                   SELECT 1 FROM ml_stock_pool_model_audit promoted
                   WHERE promoted.owner_id=l.owner_id AND promoted.pool_id=l.pool_id
                     AND promoted.horizon_days=l.horizon_days
                     AND promoted.action='promoted'
                     AND promoted.to_version_id=l.champion_version_id
               )
               AND NOT EXISTS (
                   SELECT 1 FROM ml_stock_pool_model_audit done
                   WHERE done.owner_id=l.owner_id AND done.pool_id=l.pool_id
                     AND done.horizon_days=l.horizon_days
                     AND done.action='promotion_observation_done'
                     AND done.to_version_id=l.champion_version_id
               ))
           OR EXISTS (
               SELECT 1 FROM paper_orders o
               WHERE o.account_id=b.account_id
                 AND o.status IN ('pending','partially_filled')
           )
        UNION
        SELECT p.account_id
        FROM ml_stock_pool_paired_comparison_accounts p
        JOIN ml_stock_pool_paired_comparison_runs r
          ON r.id=p.comparison_run_id
    """)).scalars().all())


def expire_paper_orders_for_day(
    trade_date: date, account_id: str | None = None,
    rollout_candidate_version_id: int | None = None,
    paired_comparison_run_id: int | None = None,
    paired_comparison_role: str | None = None,
    paired_model_version_id: int | None = None,
) -> dict:
    """Expire orders whose explicit validity date is before this execution date.

    Orders are valid through expires_on (inclusive). A null expires_on means
    good-till-cancelled. Disabled accounts are deliberately left untouched so
    an operational freeze preserves the exact reservation state for review.
    """
    if type(trade_date) is not date:
        raise ValueError("trade_date 必须是纯 date")
    paired_context = _validate_paired_execution_arguments(
        paired_comparison_run_id, paired_comparison_role, paired_model_version_id,
        rollout_candidate_version_id=rollout_candidate_version_id, account_id=account_id,
    )
    if rollout_candidate_version_id is not None and (
        isinstance(rollout_candidate_version_id, bool)
        or not isinstance(rollout_candidate_version_id, int)
        or rollout_candidate_version_id <= 0
        or rollout_candidate_version_id > 2**63 - 1 or account_id is None
    ):
        raise ValueError("候选灰度到期处理必须提供有效候选版本和专用账户")
    if paired_context and account_id is None:
        raise ValueError("paired comparison 到期处理必须限定专用账户")
    with SessionLocal() as calendar_session:
        calendar_open = calendar_session.scalar(select(TradeCalendar.is_open).where(
            TradeCalendar.market == "cn",
            TradeCalendar.trade_date == trade_date,
        ))
    if calendar_open is None:
        raise ValueError("交易日历缺失，拒绝模拟订单执行及到期状态变更")
    if int(calendar_open) != 1:
        raise ValueError("指定日期不是 A 股交易日，拒绝模拟订单执行及到期状态变更")
    now = now_shanghai_naive()
    expired = []
    with SessionLocal() as session:
        with session.begin():
            query = select(PaperOrder).where(
                PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES),
                PaperOrder.expires_on.is_not(None),
                PaperOrder.expires_on < trade_date,
            )
            if account_id is not None:
                query = query.where(PaperOrder.account_id == account_id)
            else:
                shadow_accounts = _active_shadow_rollout_account_ids(session)
                if shadow_accounts:
                    query = query.where(PaperOrder.account_id.not_in(shadow_accounts))
            orders = session.scalars(query.order_by(PaperOrder.id)).all()
            for order in orders:
                account = session.execute(
                    select(PaperAccount).where(
                        PaperAccount.id == order.account_id
                    ).with_for_update()
                ).scalar_one_or_none()
                if account is None or account.status != "active":
                    continue
                _assert_rollout_manual_mutation_scope(
                    session, account.id, rollout_candidate_version_id,
                    paired_comparison_run_id=paired_comparison_run_id,
                    paired_comparison_role=paired_comparison_role,
                    paired_model_version_id=paired_model_version_id,
                )
                _assert_candidate_order_attribution(
                    order, rollout_candidate_version_id,
                    paired_comparison_run_id=paired_comparison_run_id,
                    paired_comparison_role=paired_comparison_role,
                    paired_model_version_id=paired_model_version_id,
                )
                if (
                    account.last_execution_date is not None
                    and trade_date < account.last_execution_date
                ):
                    raise ValueError(
                        "模拟成交日期必须单调递增，拒绝旧日期处理订单到期状态"
                    )
                account_claim = session.execute(update(PaperAccount).where(
                    PaperAccount.id == account.id,
                    PaperAccount.version == account.version,
                    PaperAccount.status == "active",
                    (PaperAccount.last_execution_date.is_(None)
                     | (PaperAccount.last_execution_date <= trade_date)),
                ).values(
                    last_execution_date=trade_date,
                    version=PaperAccount.version + 1,
                    updated_at=now,
                ).execution_options(synchronize_session=False))
                order_claim = session.execute(update(PaperOrder).where(
                    PaperOrder.id == order.id,
                    PaperOrder.version == order.version,
                    PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES),
                    PaperOrder.expires_on < trade_date,
                ).values(
                    version=PaperOrder.version + 1,
                    updated_at=now,
                ).execution_options(synchronize_session=False))
                if account_claim.rowcount != 1 or order_claim.rowcount != 1:
                    raise ValueError("订单或账户状态已变化，拒绝重复执行到期处理")

                release = order.reserved_amount if order.side == "buy" else Decimal("0")
                if release < 0 or account.reserved_cash < release:
                    raise ValueError("资金预留账务不一致，拒绝订单到期处理")
                account.last_execution_date = trade_date
                account.version += 1
                account.updated_at = now
                if release:
                    account.reserved_cash -= release
                    session.add(PaperLedgerEntry(
                        id=str(uuid4()),
                        account_id=account.id,
                        idempotency_key=f"order-expire-release:{order.id}",
                        event_type="reservation_release",
                        reference_id=order.id,
                        amount=release,
                        balance_after=account.cash_balance,
                        created_at=now,
                    ))
                order.reserved_amount = Decimal("0")
                order.status = "expired"
                order.reject_reason = (
                    f"订单有效期已于 {order.expires_on.isoformat()} 结束"
                )
                order.version += 1
                order.updated_at = now
                session.flush()
                expired.append(_order_dict(order))
    return {
        "trade_date": trade_date.isoformat(),
        "expired_count": len(expired),
        "orders": expired,
    }



def _apply_paired_order_execution_date_filter(query, *, trade_date, paired_context: bool):
    if not paired_context:
        return query
    from datetime import date, datetime, time
    if not isinstance(trade_date, date) or isinstance(trade_date, datetime):
        raise ValueError("paired order trade_date 必须是纯 date")
    # Paired plans are staged after the prior session close. Same-day scheduler
    # replays must not fill orders intended for the next trading session.
    return query.where(
        PaperOrder.created_at < datetime.combine(trade_date, time.min)
    )



def execute_paper_orders_for_day(
    trade_date,
    *,
    bar_source: str,
    limit_source: str,
    account_id: str | None = None,
    max_participation_rate=Decimal("0.05"),
    commission_rate=Decimal("0.0003"),
    min_commission=Decimal("5"),
    stamp_duty_rate=Decimal("0.0005"),
    transfer_fee_rate=Decimal("0.00001"),
    slippage_rate=Decimal("0"),
    rollout_candidate_version_id: int | None = None,
    paired_comparison_run_id: int | None = None,
    paired_comparison_role: str | None = None,
    paired_model_version_id: int | None = None,
) -> dict:
    """Execute eligible paper limit orders against persisted daily snapshots.

    Each order/day is one idempotent fill attempt. All accounting effects for
    an actual fill commit in one transaction. Newly bought shares remain
    unsellable on the fill date; previous-day purchases become sellable.
    """
    from datetime import date

    if type(trade_date) is not date:
        raise ValueError("trade_date 必须是纯 date")
    paired_context = _validate_paired_execution_arguments(
        paired_comparison_run_id, paired_comparison_role, paired_model_version_id,
        rollout_candidate_version_id=rollout_candidate_version_id, account_id=account_id,
    )
    if rollout_candidate_version_id is not None and (
        isinstance(rollout_candidate_version_id, bool)
        or not isinstance(rollout_candidate_version_id, int)
        or rollout_candidate_version_id <= 0
        or rollout_candidate_version_id > 2**63 - 1 or account_id is None
    ):
        raise ValueError("候选灰度成交必须提供有效候选版本和专用账户")
    if paired_context and account_id is None:
        raise ValueError("paired comparison 成交必须限定专用账户")
    if account_id is not None:
        with SessionLocal() as scope_session:
            _assert_rollout_manual_mutation_scope(
                scope_session, account_id, rollout_candidate_version_id,
                paired_comparison_run_id=paired_comparison_run_id,
                paired_comparison_role=paired_comparison_role,
                paired_model_version_id=paired_model_version_id,
            )
    if not isinstance(bar_source, str) or not bar_source.strip() or not isinstance(limit_source, str) or not limit_source.strip():
        raise ValueError("必须明确指定行情和涨跌停数据来源")
    participation = _rate_decimal(max_participation_rate, "成交参与率")
    commission_rate = _rate_decimal(commission_rate, "佣金费率")
    min_commission = _money(min_commission)
    stamp_duty_rate = _rate_decimal(stamp_duty_rate, "印花税率")
    transfer_fee_rate = _rate_decimal(transfer_fee_rate, "过户费率")
    slippage_rate = _rate_decimal(slippage_rate, "滑点费率")
    if (not participation.is_finite() or not Decimal("0") < participation <= Decimal("1")
            or any(not x.is_finite() or x < 0 or x > Decimal("0.1")
                   for x in (commission_rate, stamp_duty_rate, transfer_fee_rate, slippage_rate))
            or min_commission < 0):
        raise ValueError("成交参与率或费用参数无效")

    # Preserve the fill-history guard even when an account has no active
    # orders: a historical replay must not mutate expiry or T+1 state.
    shadow_accounts = set()
    with SessionLocal() as session:
        latest_fill_date_query = select(func.max(PaperFill.trade_date))
        if account_id is not None:
            latest_fill_date_query = latest_fill_date_query.where(
                PaperFill.account_id == account_id
            )
        else:
            shadow_accounts = _active_shadow_rollout_account_ids(session)
            if shadow_accounts:
                latest_fill_date_query = latest_fill_date_query.where(
                    PaperFill.account_id.not_in(shadow_accounts)
                )
        latest_fill_date = session.scalar(latest_fill_date_query)
        if latest_fill_date is not None and trade_date < latest_fill_date:
            raise ValueError(
                "模拟成交日期必须单调递增；存在更晚日期的成交记录，拒绝回放历史日期"
            )
        # Expiration runs before the per-account watermark claim below. Check
        # the existing watermark first so a historical replay cannot expire
        # pending orders before the later atomic claim rejects the replay.
        latest_execution_date_query = select(func.max(PaperAccount.last_execution_date))
        if account_id is not None:
            latest_execution_date_query = latest_execution_date_query.where(
                PaperAccount.id == account_id
            )
        else:
            latest_execution_date_query = latest_execution_date_query.where(
                PaperAccount.status == "active"
            )
            if shadow_accounts:
                latest_execution_date_query = latest_execution_date_query.where(
                    PaperAccount.id.not_in(shadow_accounts)
                )
        latest_execution_date = session.scalar(latest_execution_date_query)
        if latest_execution_date is not None and trade_date < latest_execution_date:
            raise ValueError(
                "模拟成交日期必须单调递增；账户执行水位已推进，拒绝在过期前处理历史日期"
            )

    expiry_result = expire_paper_orders_for_day(
        trade_date, account_id=account_id,
        rollout_candidate_version_id=rollout_candidate_version_id,
        paired_comparison_run_id=paired_comparison_run_id,
        paired_comparison_role=paired_comparison_role,
        paired_model_version_id=paired_model_version_id,
    )

    with SessionLocal() as session:
        query = select(PaperOrder).where(PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES))
        query = _apply_paired_order_execution_date_filter(
            query, trade_date=trade_date, paired_context=paired_context,
        )
        if account_id is not None:
            query = query.where(PaperOrder.account_id == account_id)
        elif shadow_accounts:
            query = query.where(PaperOrder.account_id.not_in(shadow_accounts))
        orders = session.scalars(query.order_by(PaperOrder.created_at, PaperOrder.id)).all()
        order_ids = [row.id for row in orders]
        execution_account_ids = {row.account_id for row in orders}
        position_accounts_query = select(PaperPosition.account_id).distinct()
        if account_id is not None:
            position_accounts_query = position_accounts_query.where(
                PaperPosition.account_id == account_id
            )
        elif shadow_accounts:
            position_accounts_query = position_accounts_query.where(
                PaperPosition.account_id.not_in(shadow_accounts)
            )
        execution_account_ids.update(
            session.scalars(position_accounts_query).all()
        )
        if account_id is not None:
            account_exists = session.scalar(select(PaperAccount.id).where(
                PaperAccount.id == account_id,
                PaperAccount.status == "active",
            ))
            if account_exists is not None:
                execution_account_ids.add(account_id)
        else:
            active_accounts = session.scalars(select(PaperAccount.id).where(
                PaperAccount.id.in_(execution_account_ids),
                PaperAccount.status == "active",
            )).all() if execution_account_ids else []
            execution_account_ids = set(active_accounts)
        execution_account_ids = sorted(execution_account_ids)

    # Persist a per-account execution watermark before touching T+1 inventory.
    # The conditional UPDATE is the serialization point: a later date may
    # advance the watermark, but an older concurrent worker cannot move it
    # backwards. Every fill transaction checks the watermark again, so an
    # earlier worker that was already in flight stops after a later date wins.
    with SessionLocal() as session:
        with session.begin():
            for execution_account_id in execution_account_ids:
                claimed = session.execute(update(PaperAccount).where(
                    PaperAccount.id == execution_account_id,
                    PaperAccount.status == "active",
                    (PaperAccount.last_execution_date.is_(None)
                     | (PaperAccount.last_execution_date <= trade_date)),
                ).values(
                    last_execution_date=trade_date,
                    version=PaperAccount.version + 1,
                    updated_at=now_shanghai_naive(),
                ).execution_options(synchronize_session=False))
                if claimed.rowcount != 1:
                    raise ValueError(
                        "模拟成交日期必须单调递增；账户已有较晚执行日期或状态不可用"
                    )

    # Promote shares bought on earlier dates before evaluating today's sells.
    # Subtract today's already-recorded buys so replaying a date never unlocks
    # same-day purchases.
    with SessionLocal() as session:
        with session.begin():
            watermark_query = select(PaperAccount).where(
                PaperAccount.id.in_(execution_account_ids),
            ).order_by(PaperAccount.id).with_for_update() if execution_account_ids else None
            if watermark_query is not None:
                locked_accounts = session.scalars(watermark_query).all()
                current_watermarks = {
                    item.id for item in locked_accounts
                    if item.status == "active" and item.last_execution_date == trade_date
                }
                if current_watermarks != set(execution_account_ids):
                    raise ValueError(
                        "账户执行日期已被更新的任务推进，拒绝旧日期更新 T+1 持仓"
                    )
            # T+1 rollover must use exactly the same active-account set
            # that passed the execution watermark claim. This excludes both
            # active Shadow accounts and disabled accounts from a global run.
            position_query = select(PaperPosition).where(
                PaperPosition.account_id.in_(execution_account_ids)
            )
            positions = session.scalars(position_query).all()
            for position in positions:
                bought_today = session.scalar(select(func.coalesce(
                    func.sum(PaperFill.quantity), 0
                )).where(
                    PaperFill.account_id == position.account_id,
                    PaperFill.code == position.code,
                    PaperFill.side == "buy",
                    PaperFill.trade_date == trade_date,
                )) or 0
                target_sellable = max(0, position.quantity - int(bought_today))
                if target_sellable != position.sellable_quantity:
                    position.sellable_quantity = target_sellable
                    position.version += 1
                    position.updated_at = now_shanghai_naive()

    results = []
    for order_id in order_ids:
        now = now_shanghai_naive()
        with SessionLocal() as session:
            with session.begin():
                order = session.get(PaperOrder, order_id)
                if order is None or order.status not in _ACTIVE_ORDER_STATUSES:
                    continue
                if trade_date <= order.created_at.date():
                    results.append({"order_id": order.id, "status": "not_eligible"})
                    continue
                account = session.execute(
                    select(PaperAccount).where(PaperAccount.id == order.account_id).with_for_update()
                ).scalar_one_or_none()
                if account is None or account.status != "active":
                    results.append({"order_id": order.id, "status": "account_unavailable"})
                    continue
                _assert_rollout_manual_mutation_scope(
                    session, account.id, rollout_candidate_version_id,
                )
                _assert_candidate_order_attribution(
                    order, rollout_candidate_version_id,
                    paired_comparison_run_id=paired_comparison_run_id,
                    paired_comparison_role=paired_comparison_role,
                    paired_model_version_id=paired_model_version_id,
                )
                if (
                    (order.side == "buy" and (
                        order.reserved_amount <= 0
                        or account.reserved_cash < order.reserved_amount
                    ))
                    or (order.side == "sell" and order.reserved_amount != 0)
                ):
                    raise ValueError("订单资金预留金额无效或与账户预留余额不一致，拒绝成交")
                if account.last_execution_date != trade_date:
                    raise ValueError(
                        "账户执行日期已被更新的任务推进，拒绝旧日期继续入账"
                    )
                bar = session.scalar(select(DailyBar).where(
                    DailyBar.code == order.code,
                    DailyBar.trade_date == trade_date,
                    DailyBar.source == bar_source.strip(),
                    DailyBar.adjust_type == "none",
                ))
                limit = session.scalar(select(DailyPriceLimit).where(
                    DailyPriceLimit.code == order.code,
                    DailyPriceLimit.trade_date == trade_date,
                    DailyPriceLimit.source == limit_source.strip(),
                ))
                if bar is None or limit is None:
                    results.append({"order_id": order.id, "status": "market_snapshot_missing"})
                    continue
                snapshot = {
                    "open": bar.open, "high": bar.high, "low": bar.low,
                    "close": bar.close, "volume": bar.volume,
                    "source": bar.source, "adjust_type": bar.adjust_type,
                    "quality_status": bar.quality_status,
                    "security_status": limit.security_status,
                    "upper_limit": str(limit.upper_limit),
                    "lower_limit": str(limit.lower_limit),
                }
                order_data = {
                    "order_type": order.order_type, "side": order.side,
                    "quantity": order.quantity,
                    "filled_quantity": order.filled_quantity,
                    "limit_price": order.limit_price,
                    "created_at": order.created_at,
                }
                try:
                    decision = evaluate_daily_limit_fill(
                        order_data, snapshot, trade_date,
                        max_participation_rate=participation,
                    )
                except ValueError as exc:
                    results.append({"order_id": order.id, "status": "market_data_rejected", "reason": str(exc)})
                    continue
                if decision is None:
                    results.append({"order_id": order.id, "status": "not_filled"})
                    continue

                fill_key = f"paper-fill:{order.id}:{trade_date.isoformat()}"
                prior = session.scalar(select(PaperFill).where(PaperFill.idempotency_key == fill_key))
                if prior is not None:
                    results.append({"order_id": order.id, "status": "already_processed"})
                    continue

                quantity = int(decision["quantity"])
                price = _money(decision["price"])
                gross = _money(price * quantity)
                cumulative_gross = gross
                if order.filled_quantity:
                    previous_fills = session.scalars(select(PaperFill).where(
                        PaperFill.order_id == order.id
                    )).all()
                    cumulative_gross += sum((item.gross_amount for item in previous_fills), Decimal("0"))
                total_commission = max(cumulative_gross * commission_rate, min_commission)
                commission = _money(max(Decimal("0"), total_commission - sum(
                    (item.commission for item in session.scalars(select(PaperFill).where(PaperFill.order_id == order.id)).all()),
                    Decimal("0"),
                )))
                stamp = _money(gross * stamp_duty_rate) if order.side == "sell" else Decimal("0")
                transfer = _money(gross * transfer_fee_rate)
                slippage = _money(gross * slippage_rate)
                remaining = order.quantity - order.filled_quantity - quantity
                now_filled = order.filled_quantity + quantity
                new_reserved = Decimal("0")
                if order.side == "buy" and remaining:
                    remaining_notional = _money(Decimal(remaining) * order.limit_price)
                    remaining_total_commission = max(
                        (cumulative_gross + remaining_notional) * commission_rate,
                        min_commission,
                    )
                    remaining_commission = max(Decimal("0"), remaining_total_commission - total_commission)
                    new_reserved = _money(
                        remaining_notional + remaining_commission
                        + remaining_notional * transfer_fee_rate
                        + remaining_notional * slippage_rate
                    )

                if order.side == "buy":
                    # Unreserved account cash must not subsidize an order whose
                    # own reservation cannot cover this fill and its remainder.
                    required_order_reserve = _money(
                        gross + commission + transfer + slippage + new_reserved
                    )
                    if required_order_reserve > order.reserved_amount:
                        raise ValueError(
                            "买入成交成本及剩余订单预留超过订单原始预留金额，拒绝入账"
                        )

                # Compare-and-swap both account and order versions before
                # touching balances or positions. A concurrent executor must
                # retry rather than double-book a fill.
                account_cas = session.execute(update(PaperAccount).where(
                    PaperAccount.id == account.id,
                    PaperAccount.version == account.version,
                    PaperAccount.status == "active",
                ).values(version=PaperAccount.version + 1, updated_at=now).execution_options(synchronize_session=False))
                order_cas = session.execute(update(PaperOrder).where(
                    PaperOrder.id == order.id,
                    PaperOrder.version == order.version,
                    PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES),
                ).values(version=PaperOrder.version + 1, updated_at=now).execution_options(synchronize_session=False))
                if account_cas.rowcount != 1 or order_cas.rowcount != 1:
                    raise ValueError("订单或账户状态已变化，成交事务需要重试")

                if order.side == "buy":
                    cash_change = -(gross + commission + transfer + slippage)
                    if account.cash_balance + cash_change < account.reserved_cash - order.reserved_amount + new_reserved:
                        raise ValueError("买入成交将突破资金预留，拒绝入账")
                    position = session.get(PaperPosition, (account.id, order.code))
                    if position is None:
                        position = PaperPosition(
                            account_id=account.id, code=order.code, quantity=0,
                            sellable_quantity=0, average_cost=Decimal("0"),
                            version=1, updated_at=now,
                        )
                        session.add(position)
                    old_qty = position.quantity
                    new_qty = old_qty + quantity
                    old_cost = position.average_cost * old_qty
                    position.quantity = new_qty
                    position.average_cost = _money((old_cost + gross + commission + transfer + slippage) / new_qty)
                    position.version += 1
                    position.updated_at = now
                    account.cash_balance = _money(account.cash_balance + cash_change)
                    account.reserved_cash = _money(account.reserved_cash - order.reserved_amount + new_reserved)
                    ledger_type = "buy_fill"
                else:
                    position = session.get(PaperPosition, (account.id, order.code))
                    if position is None:
                        raise ValueError("卖出成交时持仓不存在")
                    reserved_sells = session.scalar(select(func.coalesce(
                        func.sum(PaperOrder.quantity - PaperOrder.filled_quantity), 0
                    )).where(
                        PaperOrder.account_id == account.id,
                        PaperOrder.code == order.code,
                        PaperOrder.side == "sell",
                        PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES),
                        PaperOrder.id != order.id,
                    )) or 0
                    if quantity > position.sellable_quantity - int(reserved_sells):
                        raise ValueError("卖出成交超过可卖持仓，拒绝入账")
                    cash_change = gross - commission - stamp - transfer - slippage
                    position.quantity -= quantity
                    position.sellable_quantity -= quantity
                    if position.quantity == 0:
                        position.average_cost = Decimal("0")
                    position.version += 1
                    position.updated_at = now
                    account.cash_balance = _money(account.cash_balance + cash_change)
                    ledger_type = "sell_fill"

                account.version += 1
                account.updated_at = now
                total_fees = commission + stamp + transfer + slippage
                # Rebuild from immutable fill gross amounts instead of
                # recursively weighting the already-rounded stored average.
                # Repeated partial fills can otherwise accumulate 0.0001 drift.
                order.average_fill_price = _money(cumulative_gross / now_filled)
                order.filled_quantity = now_filled
                order.cumulative_fees = _money(order.cumulative_fees + total_fees)
                order.reserved_amount = new_reserved
                order.status = "filled" if now_filled == order.quantity else "partially_filled"
                order.version += 1
                order.updated_at = now
                snapshot_id = f"{order.code}:{trade_date.isoformat()}:{bar_source.strip()}:{limit_source.strip()}"
                order.market_snapshot_id = snapshot_id
                fill = PaperFill(
                    id=str(uuid4()), account_id=account.id, order_id=order.id,
                    idempotency_key=fill_key, code=order.code, side=order.side,
                    trade_date=trade_date, quantity=quantity, price=price,
                    gross_amount=gross, commission=commission, stamp_duty=stamp,
                    transfer_fee=transfer, slippage=slippage,
                    net_cash_change=_money(cash_change),
                    market_snapshot_id=snapshot_id,
                    model_version_id=order.model_version_id,
                    model_comparison_run_id=order.model_comparison_run_id,
                    model_comparison_role=order.model_comparison_role,
                    strategy_signal_id=order.strategy_signal_id,
                    created_at=now,
                )
                session.add(fill)
                session.add(PaperLedgerEntry(
                    id=str(uuid4()), account_id=account.id,
                    idempotency_key=f"paper-ledger:{order.id}:{trade_date.isoformat()}",
                    event_type=ledger_type, reference_id=order.id,
                    amount=_money(cash_change), balance_after=account.cash_balance,
                    created_at=now,
                ))
                if order.side == "sell":
                    from ashare.paper_trading.corporate_actions import apply_dividend_tax_to_sell_fill
                    apply_dividend_tax_to_sell_fill(session, account=account, fill=fill)
                session.flush()
                results.append({
                    "order_id": order.id, "status": order.status,
                    "filled_quantity": quantity, "price": str(price),
                    "cash_change": str(cash_change),
                })

    return {
        "trade_date": trade_date.isoformat(),
        "processed": len(results),
        "expired_count": expiry_result["expired_count"],
        "expired_orders": expiry_result["orders"],
        "orders": results,
    }



def reconcile_paper_account(account_id: str) -> dict | None:
    """Return a read-only consistency report for one paper-trading account.

    This routine never repairs or mutates account state. It compares persisted
    cash reservations, active sell reservations, order/fill aggregates, and
    cumulative order fees, returning explicit discrepancies for operations.
    """
    from collections import defaultdict

    with SessionLocal() as session:
        account = session.get(PaperAccount, account_id)
        if account is None:
            return None

        discrepancies = []
        # The account's immutable opening deposit anchors the cash ledger to
        # the account's declared initial capital. A matching later cash balance
        # must not hide a missing or altered opening entry.
        opening_key = f"account-opening:{account.id}"
        opening_entry = session.scalar(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account_id,
            PaperLedgerEntry.idempotency_key == opening_key,
        ))
        if opening_entry is None:
            discrepancies.append({
                "code": "account_opening_ledger_missing",
                "expected_idempotency_key": opening_key,
                "expected_initial_cash": str(_money(account.initial_cash)),
            })
        elif (
            opening_entry.event_type != "deposit"
            or opening_entry.reference_id != account.id
            or _money(opening_entry.amount) != _money(account.initial_cash)
            or _money(opening_entry.balance_after) != _money(account.initial_cash)
        ):
            discrepancies.append({
                "code": "account_opening_ledger_mismatch",
                "ledger_entry_id": opening_entry.id,
                "ledger_event_type": opening_entry.event_type,
                "ledger_reference_id": opening_entry.reference_id,
                "ledger_amount": str(_money(opening_entry.amount)),
                "ledger_balance_after": str(_money(opening_entry.balance_after)),
                "expected_initial_cash": str(_money(account.initial_cash)),
            })
        if opening_entry is not None:
            first_ledger_timestamp = session.scalar(select(PaperLedgerEntry.created_at).where(
                PaperLedgerEntry.account_id == account_id,
            ).order_by(PaperLedgerEntry.created_at).limit(1))
            if (first_ledger_timestamp is not None
                    and first_ledger_timestamp != opening_entry.created_at):
                discrepancies.append({
                    "code": "account_opening_ledger_not_first",
                    "ledger_entry_id": opening_entry.id,
                    "first_ledger_created_at": first_ledger_timestamp.isoformat(),
                    "expected_idempotency_key": opening_key,
                })

        # Cash must never be negative, and reserved buying power must be
        # covered by the account's cash balance. Check these independently
        # from the order-sum comparison below: a corrupted account and a
        # matching corrupted order total must not appear internally consistent.
        if account.cash_balance < 0:
            discrepancies.append({
                "code": "cash_balance_negative",
                "cash_balance": str(account.cash_balance),
            })
        if account.reserved_cash < 0:
            discrepancies.append({
                "code": "reserved_cash_negative",
                "reserved_cash": str(account.reserved_cash),
            })
        if account.reserved_cash > account.cash_balance:
            discrepancies.append({
                "code": "reserved_cash_exceeds_cash_balance",
                "cash_balance": str(account.cash_balance),
                "reserved_cash": str(account.reserved_cash),
            })

        active_orders = session.scalars(select(PaperOrder).where(
            PaperOrder.account_id == account_id,
            PaperOrder.status.in_(_ACTIVE_ORDER_STATUSES),
        ).order_by(PaperOrder.id)).all()
        expected_reserved_cash = sum(
            (item.reserved_amount for item in active_orders if item.side == "buy"),
            Decimal("0"),
        )
        for item in active_orders:
            if (
                (item.side == "buy" and item.reserved_amount <= 0)
                or (item.side == "sell" and item.reserved_amount != 0)
                or item.reserved_amount < 0
            ):
                discrepancies.append({
                    "code": "order_reservation_invalid",
                    "order_id": item.id,
                    "side": item.side,
                    "reserved_amount": str(item.reserved_amount),
                })
        if _money(expected_reserved_cash) != _money(account.reserved_cash):
            discrepancies.append({
                "code": "reserved_cash_mismatch",
                "account_value": str(account.reserved_cash),
                "orders_value": str(_money(expected_reserved_cash)),
            })

        reserved_sell_by_code = defaultdict(int)
        for item in active_orders:
            if item.side == "sell":
                reserved_sell_by_code[item.code] += item.quantity - item.filled_quantity

        positions = session.scalars(select(PaperPosition).where(
            PaperPosition.account_id == account_id
        ).order_by(PaperPosition.code)).all()
        position_by_code = {item.code: item for item in positions}
        for position in positions:
            if (
                position.quantity < 0
                or position.sellable_quantity < 0
                or position.sellable_quantity > position.quantity
            ):
                discrepancies.append({
                    "code": "position_sellable_quantity_out_of_range",
                    "security_code": position.code,
                    "quantity": position.quantity,
                    "sellable_quantity": position.sellable_quantity,
                })
        for code, reserved_quantity in sorted(reserved_sell_by_code.items()):
            position = position_by_code.get(code)
            sellable = position.sellable_quantity if position is not None else 0
            if reserved_quantity > sellable:
                discrepancies.append({
                    "code": "sell_reservation_exceeds_sellable",
                    "security_code": code,
                    "reserved_quantity": reserved_quantity,
                    "sellable_quantity": sellable,
                })

        orders = session.scalars(select(PaperOrder).where(
            PaperOrder.account_id == account_id
        ).order_by(PaperOrder.id)).all()
        fills = session.scalars(select(PaperFill).where(
            PaperFill.account_id == account_id
        ).order_by(PaperFill.order_id, PaperFill.trade_date, PaperFill.id)).all()
        fills_by_order = defaultdict(list)
        order_by_id = {order.id: order for order in orders}
        for fill in fills:
            fills_by_order[fill.order_id].append(fill)
            if fill.side not in ("buy", "sell"):
                discrepancies.append({
                    "code": "fill_side_invalid",
                    "fill_id": fill.id,
                    "side": fill.side,
                })
            expected_gross = _money(Decimal(fill.quantity) * fill.price)
            # Slippage is a real cash cost and is persisted on every fill.
            # Keep reconciliation arithmetic identical to execution and NAV
            # reconstruction, otherwise every slippage-bearing rollout fill
            # is incorrectly marked as an account-integrity failure.
            expected_net_cash = _money(
                -(fill.gross_amount + fill.commission + fill.transfer_fee + fill.slippage)
                if fill.side == "buy"
                else fill.gross_amount - fill.commission - fill.stamp_duty
                - fill.transfer_fee - fill.slippage
            )
            if (
                fill.quantity <= 0
                or fill.price <= 0
                or fill.gross_amount != expected_gross
                or any(value < 0 for value in (
                    fill.commission, fill.stamp_duty, fill.transfer_fee, fill.slippage
                ))
                or _money(fill.net_cash_change) != expected_net_cash
            ):
                discrepancies.append({
                    "code": "fill_amount_arithmetic_mismatch",
                    "fill_id": fill.id,
                    "expected_gross_amount": str(expected_gross),
                    "stored_gross_amount": str(fill.gross_amount),
                    "expected_net_cash_change": str(expected_net_cash),
                    "stored_net_cash_change": str(fill.net_cash_change),
                })
            if not isinstance(fill.market_snapshot_id, str) or not fill.market_snapshot_id.strip():
                discrepancies.append({
                    "code": "fill_market_snapshot_missing",
                    "fill_id": fill.id,
                    "order_id": fill.order_id,
                })
            linked_order = order_by_id.get(fill.order_id)
            if linked_order is None:
                discrepancies.append({
                    "code": "fill_order_account_mismatch",
                    "fill_id": fill.id,
                    "order_id": fill.order_id,
                })
            else:
                if fill.strategy_signal_id != linked_order.strategy_signal_id:
                    discrepancies.append({
                        "code": "fill_strategy_signal_mismatch",
                        "fill_id": fill.id,
                        "order_id": linked_order.id,
                        "order_strategy_signal_id": linked_order.strategy_signal_id,
                        "fill_strategy_signal_id": fill.strategy_signal_id,
                    })
                if fill.code != linked_order.code or fill.side != linked_order.side:
                    discrepancies.append({
                        "code": "fill_order_identity_mismatch",
                        "fill_id": fill.id,
                        "order_id": fill.order_id,
                        "fill_code": fill.code,
                        "order_code": linked_order.code,
                        "fill_side": fill.side,
                        "order_side": linked_order.side,
                    })
                if (
                    fill.model_version_id != linked_order.model_version_id
                    or fill.model_comparison_run_id != linked_order.model_comparison_run_id
                    or fill.model_comparison_role != linked_order.model_comparison_role
                ):
                    discrepancies.append({
                        "code": "fill_model_attribution_mismatch",
                        "fill_id": fill.id,
                        "order_id": fill.order_id,
                        "order_model_version_id": linked_order.model_version_id,
                        "fill_model_version_id": fill.model_version_id,
                        "order_comparison_run_id": linked_order.model_comparison_run_id,
                        "fill_comparison_run_id": fill.model_comparison_run_id,
                        "order_comparison_role": linked_order.model_comparison_role,
                        "fill_comparison_role": fill.model_comparison_role,
                    })
                if fill.trade_date <= linked_order.created_at.date():
                    discrepancies.append({
                    "code": "fill_violates_t_plus_one",
                    "fill_id": fill.id,
                    "order_id": fill.order_id,
                    "order_created_date": linked_order.created_at.date().isoformat(),
                    "fill_trade_date": fill.trade_date.isoformat(),
                    })
                if fill.created_at < linked_order.created_at:
                    discrepancies.append({
                        "code": "fill_created_before_order",
                        "fill_id": fill.id,
                        "order_id": linked_order.id,
                        "order_created_at": linked_order.created_at.isoformat(),
                        "fill_created_at": fill.created_at.isoformat(),
                    })

        # Rebuild total position quantity from immutable fills plus separately
        # audited, idempotent share-entitlement application records.
        corporate_applications = session.scalars(select(PaperCorporateActionApplication).where(
            PaperCorporateActionApplication.account_id == account_id,
        ).order_by(
            PaperCorporateActionApplication.effective_date,
            PaperCorporateActionApplication.event_id,
        )).all()
        corporate_quantity = defaultdict(int)
        for application in corporate_applications:
            if (application.entitlement_quantity <= 0
                    or application.record_date_quantity <= 0
                    or application.effective_date < application.record_date):
                discrepancies.append({
                    "code": "corporate_action_application_invalid",
                    "corporate_action_application_id": application.id,
                    "security_code": application.code,
                })
                continue
            corporate_quantity[application.code] += application.entitlement_quantity

        settled_rights = session.scalars(select(PaperRightsIssueSubscription).where(
            PaperRightsIssueSubscription.account_id == account_id,
            PaperRightsIssueSubscription.status != "pending_allotment",
            PaperRightsIssueSubscription.new_shares_listing_date <= now_shanghai_naive().date(),
        ).order_by(PaperRightsIssueSubscription.new_shares_listing_date, PaperRightsIssueSubscription.id)).all()
        rights_quantity = defaultdict(int)
        for item in settled_rights:
            if item.allotted_quantity is None or item.allotted_quantity < 0:
                discrepancies.append({
                    "code": "rights_allotment_quantity_invalid",
                    "rights_subscription_id": item.id,
                    "security_code": item.code,
                })
                continue
            rights_quantity[item.code] += item.allotted_quantity
        fill_net_quantity = defaultdict(int)
        for fill in fills:
            signed_quantity = fill.quantity if fill.side == "buy" else -fill.quantity
            fill_net_quantity[fill.code] += signed_quantity
        for code in sorted(set(position_by_code) | set(fill_net_quantity) | set(corporate_quantity) | set(rights_quantity)):
            position = position_by_code.get(code)
            stored_quantity = position.quantity if position is not None else 0
            expected_quantity = fill_net_quantity.get(code, 0) + corporate_quantity.get(code, 0) + rights_quantity.get(code, 0)
            if stored_quantity != expected_quantity:
                discrepancies.append({
                    "code": "position_fill_quantity_mismatch",
                    "security_code": code,
                    "position_quantity": stored_quantity,
                    "fill_quantity": fill_net_quantity.get(code, 0),
                    "corporate_action_quantity": corporate_quantity.get(code, 0),
                    "rights_allotment_quantity": rights_quantity.get(code, 0),
                    "expected_quantity": expected_quantity,
                })

        # Rebuild weighted position cost from immutable fills using the same
        # per-buy rounding rule as execution. Selling preserves average cost
        # until the position is fully closed, when execution resets it to zero.
        fills_by_code = defaultdict(list)
        for fill in fills:
            fills_by_code[fill.code].append(fill)
        applications_by_code = defaultdict(list)
        for application in corporate_applications:
            applications_by_code[application.code].append(application)
        rights_by_code = defaultdict(list)
        for item in settled_rights:
            if item.allotted_quantity:
                rights_by_code[item.code].append(item)
        for code in sorted(set(position_by_code) | set(fills_by_code) | set(applications_by_code) | set(rights_by_code)):
            replay_quantity = 0
            replay_average_cost = Decimal("0")
            replay_valid = True
            replay_events = [
                (fill.trade_date, 1, fill.created_at, fill.id, "fill", fill)
                for fill in fills_by_code.get(code, [])
            ] + [
                (application.effective_date, 0, application.applied_at,
                 application.id, "corporate_action", application)
                for application in applications_by_code.get(code, [])
            ] + [
                (item.new_shares_listing_date, 0, item.settled_at,
                 item.id, "rights_allotment", item)
                for item in rights_by_code.get(code, [])
            ]
            for _, _, _, _, event_kind, event in sorted(
                replay_events, key=lambda item: item[:4]
            ):
                if event_kind == "rights_allotment":
                    entitlement = int(event.allotted_quantity or 0)
                    if entitlement <= 0 or replay_quantity < 0:
                        replay_valid = False
                        break
                    new_quantity = replay_quantity + entitlement
                    buy_cost = Decimal(str(event.subscription_price)) * entitlement
                    replay_average_cost = _money(
                        (replay_average_cost * replay_quantity + buy_cost) / new_quantity
                    )
                    replay_quantity = new_quantity
                    continue
                if event_kind == "corporate_action":
                    entitlement = int(event.entitlement_quantity)
                    if entitlement <= 0 or replay_quantity < 0:
                        replay_valid = False
                        break
                    new_quantity = replay_quantity + entitlement
                    replay_average_cost = _money(
                        (replay_average_cost * replay_quantity) / new_quantity
                    )
                    replay_quantity = new_quantity
                    continue
                fill = event
                if fill.quantity <= 0 or fill.side not in {"buy", "sell"}:
                    replay_valid = False
                    break
                if fill.side == "buy":
                    new_quantity = replay_quantity + fill.quantity
                    buy_cost = (
                        fill.gross_amount + fill.commission
                        + fill.transfer_fee + fill.slippage
                    )
                    replay_average_cost = _money(
                        (replay_average_cost * replay_quantity + buy_cost)
                        / new_quantity
                    )
                    replay_quantity = new_quantity
                else:
                    replay_quantity -= fill.quantity
                    if replay_quantity < 0:
                        replay_valid = False
                        break
                    if replay_quantity == 0:
                        replay_average_cost = Decimal("0")
            if not replay_valid:
                continue
            position = position_by_code.get(code)
            stored_average_cost = (
                _money(position.average_cost) if position is not None
                else Decimal("0.0000")
            )
            expected_average_cost = _money(replay_average_cost)
            if stored_average_cost != expected_average_cost:
                discrepancies.append({
                    "code": "position_average_cost_mismatch",
                    "security_code": code,
                    "position_average_cost": str(stored_average_cost),
                    "fill_rebuilt_average_cost": str(expected_average_cost),
                    "position_quantity": position.quantity if position is not None else 0,
                    "fill_rebuilt_quantity": replay_quantity,
                    "corporate_action_application_count": len(applications_by_code.get(code, [])),
                })

        valid_order_statuses = set(_ACTIVE_ORDER_STATUSES) | {
            "filled", "cancelled", "rejected", "expired",
        }
        for order in orders:
            if order.strategy_signal_id is not None:
                signal = session.execute(text("""
                    SELECT owner_id,code,action,execute_date
                    FROM paper_strategy_signals WHERE signal_id=:signal_id
                """), {"signal_id": order.strategy_signal_id}).mappings().one_or_none()
                owner_match = session.execute(text("""
                    SELECT 1 FROM app_user_paper_accounts
                    WHERE account_id=:account_id AND user_id=:owner_id
                """), {
                    "account_id": account_id,
                    "owner_id": signal["owner_id"] if signal is not None else "",
                }).scalar_one_or_none()
                if (signal is None or owner_match is None or signal["code"] != order.code
                        or signal["action"] != order.side or signal["execute_date"] is None
                        or signal["execute_date"] > order.created_at.date()):
                    discrepancies.append({
                        "code": "order_strategy_signal_invalid",
                        "order_id": order.id,
                        "strategy_signal_id": order.strategy_signal_id,
                    })
            tagged_model_order = (
                (order.reason or "").startswith("stock-pool-model:")
                or (order.reason or "").startswith("stock-pool-pair:")
            )
            attribution_complete = (
                order.model_version_id is not None
                and order.model_version_id > 0
                and order.model_comparison_role in {"candidate", "incumbent"}
                and (
                    (order.model_comparison_run_id is None
                     and order.model_comparison_role == "candidate"
                     and (order.reason or "").startswith(
                         f"stock-pool-model:{order.model_version_id};"
                     ))
                    or (
                        order.model_comparison_run_id is not None
                        and order.model_comparison_run_id > 0
                        and (order.reason or "").startswith(
                            f"stock-pool-pair:{order.model_comparison_run_id}:"
                            f"{order.model_comparison_role}:{order.model_version_id};"
                        )
                    )
                )
            )
            attribution_present = any(value is not None for value in (
                order.model_version_id,
                order.model_comparison_run_id,
                order.model_comparison_role,
            ))
            if (tagged_model_order or attribution_present) and not attribution_complete:
                discrepancies.append({
                    "code": "order_model_attribution_incomplete",
                    "order_id": order.id,
                    "model_version_id": order.model_version_id,
                    "model_comparison_run_id": order.model_comparison_run_id,
                    "model_comparison_role": order.model_comparison_role,
                })
            if order.filled_quantity > 0 and (
                not isinstance(order.market_snapshot_id, str)
                or not order.market_snapshot_id.strip()
            ):
                discrepancies.append({
                    "code": "order_market_snapshot_missing",
                    "order_id": order.id,
                    "filled_quantity": order.filled_quantity,
                })
            if order.status not in valid_order_statuses:
                discrepancies.append({
                    "code": "order_status_invalid",
                    "order_id": order.id,
                    "status": order.status,
                })
            if order.side not in ("buy", "sell"):
                discrepancies.append({
                    "code": "order_side_invalid",
                    "order_id": order.id,
                    "side": order.side,
                })
            order_fills = fills_by_order.get(order.id, [])
            fill_quantity = sum(item.quantity for item in order_fills)
            fill_gross = sum((item.gross_amount for item in order_fills), Decimal("0"))
            expected_average_fill_price = (
                _money(fill_gross / fill_quantity) if fill_quantity else Decimal("0.0000")
            )
            if _money(order.average_fill_price) != expected_average_fill_price:
                discrepancies.append({
                    "code": "order_average_fill_price_mismatch",
                    "order_id": order.id,
                    "order_average_fill_price": str(_money(order.average_fill_price)),
                    "fill_average_price": str(expected_average_fill_price),
                })
            fill_fees = sum((
                item.commission + item.stamp_duty + item.transfer_fee + item.slippage
                for item in order_fills
            ), Decimal("0"))
            if fill_quantity != order.filled_quantity:
                discrepancies.append({
                    "code": "order_fill_quantity_mismatch",
                    "order_id": order.id,
                    "order_quantity": order.filled_quantity,
                    "fill_quantity": fill_quantity,
                })
            if _money(fill_fees) != _money(order.cumulative_fees):
                discrepancies.append({
                    "code": "order_fee_mismatch",
                    "order_id": order.id,
                    "order_fees": str(order.cumulative_fees),
                    "fill_fees": str(_money(fill_fees)),
                })
            if order.quantity <= 0:
                discrepancies.append({
                    "code": "order_quantity_invalid",
                    "order_id": order.id,
                    "quantity": order.quantity,
                })
            if order.filled_quantity < 0 or order.filled_quantity > order.quantity:
                discrepancies.append({
                    "code": "order_filled_quantity_out_of_range",
                    "order_id": order.id,
                    "quantity": order.quantity,
                    "filled_quantity": order.filled_quantity,
                })
            if order.reserved_amount < 0:
                discrepancies.append({
                    "code": "order_reserved_amount_negative",
                    "order_id": order.id,
                    "reserved_amount": str(order.reserved_amount),
                })
            if order.side == "sell" and order.reserved_amount != 0:
                discrepancies.append({
                    "code": "sell_order_cash_reservation_unexpected",
                    "order_id": order.id,
                    "reserved_amount": str(order.reserved_amount),
                })
            if (
                order.status not in _ACTIVE_ORDER_STATUSES
                and order.reserved_amount != 0
            ):
                discrepancies.append({
                    "code": "terminal_order_reservation_not_released",
                    "order_id": order.id,
                    "status": order.status,
                    "reserved_amount": str(order.reserved_amount),
                })
            if order.status == "filled" and order.filled_quantity != order.quantity:
                discrepancies.append({
                    "code": "filled_status_quantity_mismatch",
                    "order_id": order.id,
                })
            if (order.status == "partially_filled"
                    and not 0 < order.filled_quantity < order.quantity):
                discrepancies.append({
                    "code": "partial_status_quantity_mismatch",
                    "order_id": order.id,
                    "quantity": order.quantity,
                    "filled_quantity": order.filled_quantity,
                })
            if order.status == "pending" and order.filled_quantity != 0:
                discrepancies.append({
                    "code": "pending_order_has_fills",
                    "order_id": order.id,
                    "filled_quantity": order.filled_quantity,
                })
            if order.status in ("pending", "cancelled", "rejected", "expired") and order.filled_quantity == order.quantity and order.quantity > 0:
                discrepancies.append({
                    "code": "order_status_quantity_mismatch",
                    "order_id": order.id,
                    "status": order.status,
                })

        # Every buy order must have exactly its immutable initial reservation
        # posting. Without this check, a missing reservation event can be hidden
        # by a coincidentally matching current reserved_cash aggregate.
        reservation_entries = session.scalars(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account_id,
            PaperLedgerEntry.event_type == "buy_reservation",
        )).all()
        reservation_by_key = {entry.idempotency_key: entry for entry in reservation_entries}
        expected_reservation_keys = set()
        for order in orders:
            key = f"order-reserve:{order.id}"
            if order.side != "buy":
                continue
            expected_reservation_keys.add(key)
            entry = reservation_by_key.get(key)
            if entry is None:
                discrepancies.append({
                    "code": "buy_reservation_ledger_missing",
                    "order_id": order.id,
                    "expected_idempotency_key": key,
                })
            elif entry.reference_id != order.id or entry.amount >= 0:
                discrepancies.append({
                    "code": "buy_reservation_ledger_mismatch",
                    "order_id": order.id,
                    "ledger_entry_id": entry.id,
                    "ledger_reference_id": entry.reference_id,
                    "ledger_amount": str(entry.amount),
                })
        for entry in reservation_entries:
            if entry.idempotency_key not in expected_reservation_keys:
                discrepancies.append({
                    "code": "orphan_buy_reservation_ledger",
                    "ledger_entry_id": entry.id,
                    "order_id": entry.reference_id,
                    "idempotency_key": entry.idempotency_key,
                })

        release_entries = session.scalars(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account_id,
            PaperLedgerEntry.event_type == "reservation_release",
        )).all()
        releases_by_order = defaultdict(list)
        for entry in release_entries:
            releases_by_order[entry.reference_id].append(entry)
            linked_order = order_by_id.get(entry.reference_id)
            if (linked_order is None or entry.amount <= 0
                    or not entry.idempotency_key.startswith((
                        "order-release:", "order-reject-release:", "order-expire-release:",
                    ))):
                discrepancies.append({
                    "code": "reservation_release_ledger_invalid",
                    "ledger_entry_id": entry.id,
                    "order_id": entry.reference_id,
                    "amount": str(entry.amount),
                    "idempotency_key": entry.idempotency_key,
                })
        for order in orders:
            order_releases = releases_by_order.get(order.id, [])
            if len(order_releases) > 1:
                discrepancies.append({
                    "code": "reservation_release_duplicated",
                    "order_id": order.id,
                    "release_count": len(order_releases),
                })
            if (order.side == "buy"
                    and order.status in {"cancelled", "rejected", "expired"}
                    and not order_releases):
                discrepancies.append({
                    "code": "terminal_buy_reservation_release_missing",
                    "order_id": order.id,
                    "status": order.status,
                })

        # Each order's immutable fills must agree with its cash ledger postings.
        # This catches missing or altered postings even when unrelated movements
        # happen to leave the account-wide cash total unchanged.
        cash_fill_ledger = session.scalars(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account_id,
            PaperLedgerEntry.event_type.in_(("buy_fill", "sell_fill")),
        )).all()
        ledger_by_key = {entry.idempotency_key: entry for entry in cash_fill_ledger}
        for entry in cash_fill_ledger:
            if not entry.reference_id:
                discrepancies.append({
                    "code": "fill_ledger_missing_order_reference",
                    "ledger_entry_id": entry.id,
                })

        known_order_ids = {order.id for order in orders}
        expected_ledger_keys = set()
        for order in orders:
            order_fills = fills_by_order.get(order.id, [])
            expected_event_type = "buy_fill" if order.side == "buy" else "sell_fill"
            for fill in order_fills:
                expected_key = f"paper-ledger:{order.id}:{fill.trade_date.isoformat()}"
                expected_ledger_keys.add(expected_key)
                entry = ledger_by_key.get(expected_key)
                if entry is None:
                    discrepancies.append({
                        "code": "fill_ledger_entry_missing",
                        "order_id": order.id,
                        "fill_id": fill.id,
                        "expected_idempotency_key": expected_key,
                    })
                    continue
                if (
                    entry.reference_id != order.id
                    or entry.event_type != expected_event_type
                    or _money(entry.amount) != _money(fill.net_cash_change)
                ):
                    discrepancies.append({
                        "code": "fill_ledger_entry_mismatch",
                        "order_id": order.id,
                        "fill_id": fill.id,
                        "ledger_entry_id": entry.id,
                        "expected_event_type": expected_event_type,
                        "ledger_event_type": entry.event_type,
                        "expected_amount": str(_money(fill.net_cash_change)),
                        "ledger_amount": str(_money(entry.amount)),
                    })

        for entry in cash_fill_ledger:
            if entry.idempotency_key not in expected_ledger_keys:
                discrepancies.append({
                    "code": "unexpected_fill_ledger_entry",
                    "order_id": entry.reference_id,
                    "ledger_entry_id": entry.id,
                    "idempotency_key": entry.idempotency_key,
                })
            if entry.reference_id not in known_order_ids:
                discrepancies.append({
                    "code": "orphan_fill_ledger_entry",
                    "order_id": entry.reference_id,
                    "ledger_cash_change": str(_money(entry.amount)),
                })

        # Reject ledger event types that have no implemented accounting
        # semantics. Silently excluding an unknown event from both cash and
        # reservation reconstruction could make a corrupted account appear
        # consistent. Corporate-action and fee-adjustment events are known
        # but remain separately unsupported until their entitlement contract
        # is implemented below.
        supported_ledger_event_types = {
            "deposit", "withdrawal", "buy_reservation",
            "reservation_release", "buy_fill", "sell_fill",
            "corporate_action", "fee_adjustment",
        }
        all_ledger_entries = session.scalars(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account_id,
        ).order_by(PaperLedgerEntry.created_at, PaperLedgerEntry.id)).all()
        for entry in all_ledger_entries:
            if entry.event_type not in supported_ledger_event_types:
                discrepancies.append({
                    "code": "unsupported_ledger_event_type",
                    "ledger_entry_id": entry.id,
                    "event_type": entry.event_type,
                    "reference_id": entry.reference_id,
                    "amount": str(entry.amount),
                    "idempotency_key": entry.idempotency_key,
                })

        # Only explicitly supported corporate-action applications may pass
        # the account reconciliation below; all other adjustments fail closed.
        unsupported_adjustment_entries = session.scalars(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account_id,
            PaperLedgerEntry.event_type.in_(("corporate_action", "fee_adjustment")),
        ).order_by(PaperLedgerEntry.created_at, PaperLedgerEntry.id)).all()
        cash_dividend_applications = session.scalars(select(PaperCashDividendApplication).where(
            PaperCashDividendApplication.account_id == account_id,
        ).order_by(PaperCashDividendApplication.payment_date, PaperCashDividendApplication.event_id)).all()
        dividend_application_keys = {f"cash-dividend:{item.id}" for item in cash_dividend_applications}
        for application in cash_dividend_applications:
            entry = session.scalar(select(PaperLedgerEntry).where(
                PaperLedgerEntry.account_id == account_id,
                PaperLedgerEntry.idempotency_key == f"cash-dividend:{application.id}",
            ))
            if (entry is None or entry.event_type != "corporate_action"
                    or entry.reference_id != application.id
                    or _money(entry.amount) != _money(application.gross_amount)
                    or entry.amount <= 0):
                discrepancies.append({
                    "code": "cash_dividend_ledger_application_mismatch",
                    "cash_dividend_application_id": application.id,
                    "ledger_entry_id": entry.id if entry is not None else None,
                    "expected_gross_amount": str(application.gross_amount),
                    "ledger_amount": str(entry.amount) if entry is not None else None,
                })
        dividend_tax_lots = session.scalars(select(PaperDividendTaxLot).where(
            PaperDividendTaxLot.account_id == account_id,
        )).all()
        dividend_tax_allocations = session.scalars(select(PaperDividendTaxAllocation).where(
            PaperDividendTaxAllocation.account_id == account_id,
        )).all()
        dividend_tax_keys = {f"cash-dividend-tax:{x.id}" for x in dividend_tax_allocations if _money(x.tax_amount) > 0}
        lots_by_id = {x.id: x for x in dividend_tax_lots}
        allocations_by_lot = defaultdict(int)
        lots_by_application = defaultdict(int)
        for lot in dividend_tax_lots:
            lots_by_application[lot.application_id] += lot.original_quantity
        for allocation in dividend_tax_allocations:
            lot = lots_by_id.get(allocation.tax_lot_id)
            fill = session.get(PaperFill, allocation.fill_id)
            application = session.get(PaperCashDividendApplication, allocation.application_id)
            expected_tax = _money(lot.cash_per_share * allocation.sold_quantity * allocation.tax_rate) if lot else Decimal("-1")
            if (lot is None or fill is None or application is None
                    or not application.tax_lots_initialized
                    or lot.application_id != allocation.application_id
                    or lot.account_id != account_id or fill.account_id != account_id
                    or fill.side != "sell" or fill.code != lot.code
                    or allocation.sale_date != fill.trade_date
                    or allocation.sale_date <= application.record_date
                    or allocation.sold_quantity <= 0
                    or allocation.tax_rate not in (Decimal("0"), Decimal("0.1"), Decimal("0.2"))
                    or _money(expected_tax) != _money(allocation.tax_amount)):
                discrepancies.append({"code": "cash_dividend_fifo_tax_allocation_invalid", "tax_allocation_id": allocation.id})
            allocations_by_lot[allocation.tax_lot_id] += allocation.sold_quantity
            tax_entry = session.scalar(select(PaperLedgerEntry).where(
                PaperLedgerEntry.account_id == account_id,
                PaperLedgerEntry.idempotency_key == f"cash-dividend-tax:{allocation.id}",
            ))
            if allocation.tax_amount > 0 and (
                tax_entry is None or tax_entry.event_type != "corporate_action"
                or tax_entry.reference_id != allocation.id
                or _money(tax_entry.amount) != -_money(allocation.tax_amount)
            ):
                discrepancies.append({"code": "cash_dividend_tax_ledger_mismatch", "tax_allocation_id": allocation.id})
            if allocation.tax_amount == 0 and tax_entry is not None:
                discrepancies.append({"code": "zero_cash_dividend_tax_has_ledger", "tax_allocation_id": allocation.id})
        for lot in dividend_tax_lots:
            if (allocations_by_lot[lot.id] > lot.original_quantity
                    or lot.remaining_quantity != lot.original_quantity - allocations_by_lot[lot.id]):
                discrepancies.append({"code": "cash_dividend_fifo_tax_lot_quantity_mismatch", "tax_lot_id": lot.id})
        for application in cash_dividend_applications:
            if application.tax_lots_initialized and lots_by_application[application.id] != application.eligible_quantity:
                discrepancies.append({"code": "cash_dividend_fifo_tax_lot_entitlement_mismatch", "cash_dividend_application_id": application.id})
            if (not application.tax_lots_initialized and any(
                    fill.code == application.code and fill.side == "sell"
                    and fill.trade_date > application.record_date for fill in fills)):
                discrepancies.append({
                    "code": "cash_dividend_legacy_tax_lots_not_initialized",
                    "cash_dividend_application_id": application.id,
                })
        rights_subscriptions = session.scalars(select(PaperRightsIssueSubscription).where(
            PaperRightsIssueSubscription.account_id == account_id,
        ).order_by(PaperRightsIssueSubscription.created_at, PaperRightsIssueSubscription.id)).all()
        rights_subscription_keys = {f"rights-subscription:{item.id}" for item in rights_subscriptions}
        rights_refund_keys = {f"rights-refund:{item.id}" for item in rights_subscriptions if item.refund_amount is not None and _money(item.refund_amount) > 0}
        for application in rights_subscriptions:
            entry = session.scalar(select(PaperLedgerEntry).where(
                PaperLedgerEntry.account_id == account_id,
                PaperLedgerEntry.idempotency_key == f"rights-subscription:{application.id}",
            ))
            settled = application.status != "pending_allotment"
            refund_entry = session.scalar(select(PaperLedgerEntry).where(
                PaperLedgerEntry.account_id == account_id,
                PaperLedgerEntry.idempotency_key == f"rights-refund:{application.id}",
            ))
            if (entry is None or entry.event_type != "corporate_action"
                    or entry.reference_id != application.id
                    or _money(entry.amount) != -_money(application.subscription_amount)
                    or entry.amount >= 0
                    or application.subscribed_quantity <= 0
                    or application.entitled_quantity != application.subscribed_quantity + application.unsubscribed_quantity
                    or (not settled and (application.allotted_quantity is not None or application.refund_amount is not None))
                    or (settled and (
                        application.allotted_quantity is None
                        or application.allotted_quantity < 0
                        or application.allotted_quantity > application.subscribed_quantity
                        or application.waived_quantity != application.unsubscribed_quantity
                        or application.refund_amount is None
                        or _money(application.refund_amount) != _money(
                            application.subscription_amount - application.subscription_price * application.allotted_quantity
                        )
                        or (application.refund_amount > 0 and (
                            refund_entry is None or refund_entry.event_type != "corporate_action"
                            or refund_entry.reference_id != application.id
                            or _money(refund_entry.amount) != _money(application.refund_amount)
                        ))
                        or (application.refund_amount == 0 and refund_entry is not None)
                    ))):
                discrepancies.append({
                    "code": "rights_subscription_ledger_application_mismatch",
                    "rights_subscription_id": application.id,
                    "ledger_entry_id": entry.id if entry is not None else None,
                })
        for entry in unsupported_adjustment_entries:
            if entry.event_type == "corporate_action" and (
                entry.idempotency_key in dividend_application_keys
                or entry.idempotency_key in dividend_tax_keys
                or entry.idempotency_key in rights_subscription_keys
                or entry.idempotency_key in rights_refund_keys
            ):
                continue
            discrepancies.append({
                "code": "unsupported_account_adjustment_ledger",
                "ledger_entry_id": entry.id,
                "event_type": entry.event_type,
                "reference_id": entry.reference_id,
                "amount": str(entry.amount),
                "idempotency_key": entry.idempotency_key,
            })

        # Cash-affecting ledger event types have fixed sign semantics. A
        # corrupted positive withdrawal (or negative deposit) can otherwise
        # preserve the account-wide sum while falsifying the transaction history.
        cash_ledger_entries = session.scalars(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account_id,
            PaperLedgerEntry.event_type.in_(
                ("deposit", "withdrawal", "buy_fill", "sell_fill", "corporate_action")
            ),
        ).order_by(PaperLedgerEntry.created_at, PaperLedgerEntry.id)).all()
        expected_sign = {
            "deposit": 1,
            "withdrawal": -1,
            "buy_fill": -1,
            "sell_fill": 1,
        }
        running_cash_balance = Decimal("0")
        # Equal timestamps do not establish posting order. Reconstruct each
        # timestamp group only when its immutable balance_after chain is unique;
        # otherwise fail closed rather than ordering UUIDs as if they were time.
        index = 0
        while index < len(cash_ledger_entries):
            timestamp = cash_ledger_entries[index].created_at
            group = []
            while (index < len(cash_ledger_entries)
                   and cash_ledger_entries[index].created_at == timestamp):
                group.append(cash_ledger_entries[index])
                index += 1
            remaining = list(group)
            group_balance = running_cash_balance
            while remaining:
                candidates = [
                    entry for entry in remaining
                    if _money(group_balance + entry.amount) == _money(entry.balance_after)
                ]
                if len(candidates) != 1:
                    discrepancy_code = (
                        "cash_ledger_order_ambiguous" if len(candidates) > 1
                        else "cash_ledger_running_balance_mismatch"
                    )
                    for entry in remaining:
                        sign = expected_sign.get(entry.event_type)
                        if entry.event_type == "corporate_action":
                            sign = (
                                1 if entry.idempotency_key.startswith(("cash-dividend:", "rights-refund:"))
                                else -1 if entry.idempotency_key.startswith(("rights-subscription:", "cash-dividend-tax:"))
                                else None
                            )
                        if sign is None or (entry.amount > 0) != (sign > 0):
                            discrepancies.append({
                                "code": "cash_ledger_event_sign_invalid",
                                "ledger_entry_id": entry.id,
                                "event_type": entry.event_type,
                                "amount": str(entry.amount),
                            })
                        discrepancies.append({
                            "code": discrepancy_code,
                            "ledger_entry_id": entry.id,
                            "event_type": entry.event_type,
                            "stored_balance_after": str(entry.balance_after),
                            "expected_balance_after": None,
                        })
                    group_balance = _money(
                        group_balance + sum((entry.amount for entry in remaining), Decimal("0"))
                    )
                    remaining.clear()
                    break
                entry = candidates[0]
                sign = expected_sign.get(entry.event_type)
                if entry.event_type == "corporate_action":
                    sign = (
                        1 if entry.idempotency_key.startswith(("cash-dividend:", "rights-refund:"))
                        else -1 if entry.idempotency_key.startswith(("rights-subscription:", "cash-dividend-tax:"))
                        else None
                    )
                if sign is None or (entry.amount > 0) != (sign > 0):
                    discrepancies.append({
                        "code": "cash_ledger_event_sign_invalid",
                        "ledger_entry_id": entry.id,
                        "event_type": entry.event_type,
                        "amount": str(entry.amount),
                    })
                group_balance = _money(group_balance + entry.amount)
                remaining.remove(entry)
            running_cash_balance = group_balance

        # Rebuild cash from immutable cash-affecting ledger entries. Reservation
        # events deliberately do not change cash_balance and are excluded.
        expected_cash_balance = _money(running_cash_balance)
        if expected_cash_balance != _money(account.cash_balance):
            discrepancies.append({
                "code": "cash_ledger_balance_mismatch",
                "account_balance": str(account.cash_balance),
                "ledger_rebuilt_balance": str(expected_cash_balance),
            })

        # Add stable entity context to every discrepancy so the terminal can
        # locate the affected security, order/fill attribution, and ledger row
        # without parsing human-readable reason text.
        fills_by_id = {item.id: item for item in fills}
        ledger_by_id = {
            item.id: item
            for item in session.scalars(select(PaperLedgerEntry).where(
                PaperLedgerEntry.account_id == account_id
            )).all()
        }
        for discrepancy in discrepancies:
            order = order_by_id.get(discrepancy.get("order_id"))
            fill = fills_by_id.get(discrepancy.get("fill_id"))
            ledger = ledger_by_id.get(discrepancy.get("ledger_entry_id"))
            if fill is not None:
                order = order or order_by_id.get(fill.order_id)
                discrepancy.setdefault("fill_security_code", fill.code)
                discrepancy.setdefault("fill_model_version_id", fill.model_version_id)
                discrepancy.setdefault("fill_model_comparison_run_id", fill.model_comparison_run_id)
                discrepancy.setdefault("fill_model_comparison_role", fill.model_comparison_role)
            if order is not None:
                discrepancy.setdefault("security_code", order.code)
                discrepancy.setdefault("order_model_version_id", order.model_version_id)
                discrepancy.setdefault("order_model_comparison_run_id", order.model_comparison_run_id)
                discrepancy.setdefault("order_model_comparison_role", order.model_comparison_role)
            if ledger is not None:
                discrepancy.setdefault("ledger_event_type", ledger.event_type)
                discrepancy.setdefault("idempotency_key", ledger.idempotency_key)
                discrepancy.setdefault("ledger_reference_id", ledger.reference_id)

        return {
            "account_id": account_id,
            "status": "consistent" if not discrepancies else "inconsistent",
            # Lifecycle promotion/observation consumes this explicit gate.
            # Missing or inconsistent reconciliation must never be interpreted
            # as permission to promote a candidate.
            "promotion_eligible": not discrepancies,
            "cash_balance": str(account.cash_balance),
            "reserved_cash": str(account.reserved_cash),
            "expected_reserved_cash": str(_money(expected_reserved_cash)),
            "active_order_count": len(active_orders),
            "position_count": len(positions),
            "order_count": len(orders),
            "fill_count": len(fills),
            "discrepancy_count": len(discrepancies),
            "discrepancies": discrepancies,
            "read_only": True,
        }



def set_account_enabled(account_id: str, enabled: bool) -> dict | None:
    """Freeze or resume a paper account using optimistic concurrency.

    Resuming is fail-closed: a fresh reconciliation must be clean. Disabling
    immediately blocks new orders, cash movements, and execution through the
    existing account-status guards. Existing reservations are preserved.
    """
    if type(enabled) is not bool:
        raise ValueError("enabled 必须为布尔值")
    with SessionLocal() as session:
        with session.begin():
            account = session.get(PaperAccount, account_id)
            if account is None:
                return None
            target = "active" if enabled else "disabled"
            if account.status == target:
                return _account_dict(account)
            if enabled:
                report = reconcile_paper_account(account_id)
                if report is None:
                    return None
                if report["status"] != "consistent":
                    raise ValueError("账户账务存在差异，必须完成核查后才能恢复")
            changed = session.execute(update(PaperAccount).where(
                PaperAccount.id == account_id,
                PaperAccount.version == account.version,
                PaperAccount.status == account.status,
            ).values(
                status=target,
                version=PaperAccount.version + 1,
                updated_at=now_shanghai_naive(),
            ).execution_options(synchronize_session=False))
            if changed.rowcount != 1:
                raise ValueError("账户状态已变化，请重新核查后重试")
            account.status = target
            account.version += 1
            return _account_dict(account)


def apply_cash_movement(
    account_id: str,
    client_transaction_id: str,
    event_type: str,
    amount,
) -> dict:
    """Atomically deposit or withdraw simulation cash with idempotent ledgering."""
    if not isinstance(client_transaction_id, str) or not client_transaction_id.strip() or len(client_transaction_id.strip()) > 128:
        raise ValueError("client_transaction_id 必须为 1 至 128 个字符")
    client_transaction_id = client_transaction_id.strip()
    try:
        client_transaction_id.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("client_transaction_id 包含无效 Unicode 字符") from exc
    if any(ord(char) < 32 or ord(char) == 127 for char in client_transaction_id):
        raise ValueError("client_transaction_id 不能包含控制字符")
    if event_type not in ("deposit", "withdrawal"):
        raise ValueError("event_type 仅支持 deposit/withdrawal")
    value = _money(amount)
    if value <= 0 or value > Decimal("9999999999999999.9999"):
        raise ValueError("金额必须为允许范围内的正数")
    signed_amount = value if event_type == "deposit" else -value
    digest = sha256(f"{account_id}:{client_transaction_id}".encode("utf-8")).hexdigest()
    idempotency_key = f"cash:{digest}"
    now = now_shanghai_naive()

    with SessionLocal() as session:
        with session.begin():
            existing = session.scalar(select(PaperLedgerEntry).where(
                PaperLedgerEntry.idempotency_key == idempotency_key
            ))
            if existing is not None:
                if existing.event_type != event_type or existing.amount != signed_amount:
                    raise ValueError("client_transaction_id 已用于不同资金操作")
                account = session.get(PaperAccount, account_id)
                if account is None:
                    raise LookupError("模拟账户不存在")
                return {
                    "account_id": account_id,
                    "transaction_id": client_transaction_id,
                    "event_type": event_type,
                    "amount": str(value),
                    "cash_balance": str(account.cash_balance),
                    "idempotent_replay": True,
                }

            # Serialize cash mutations on the account row. After waiting for
            # this lock, repeat the idempotency lookup as a locking/current read:
            # a concurrent request with the same client key may have committed
            # while this transaction was waiting (MySQL REPEATABLE READ).
            account = session.execute(
                select(PaperAccount).where(PaperAccount.id == account_id).with_for_update()
            ).scalar_one_or_none()
            if account is None:
                raise LookupError("模拟账户不存在")

            concurrent_existing = session.scalar(select(PaperLedgerEntry).where(
                PaperLedgerEntry.idempotency_key == idempotency_key
            ).with_for_update())
            if concurrent_existing is not None:
                if concurrent_existing.event_type != event_type or concurrent_existing.amount != signed_amount:
                    raise ValueError("client_transaction_id 已用于不同资金操作")
                return {
                    "account_id": account_id,
                    "transaction_id": client_transaction_id.strip(),
                    "event_type": event_type,
                    "amount": str(value),
                    "cash_balance": str(account.cash_balance),
                    "idempotent_replay": True,
                }

            if account.status != "active":
                raise ValueError("模拟账户不可用")
            _assert_rollout_manual_mutation_scope(session, account_id, None)
            if event_type == "withdrawal" and account.cash_balance - account.reserved_cash < value:
                raise ValueError("可用资金不足，不能提取已预留资金")

            new_balance = _money(account.cash_balance + signed_amount)
            if new_balance < account.reserved_cash:
                raise ValueError("资金变动会导致账户余额低于已预留资金")
            changed = session.execute(update(PaperAccount).where(
                PaperAccount.id == account_id,
                PaperAccount.version == account.version,
                PaperAccount.status == "active",
            ).values(
                cash_balance=new_balance,
                version=PaperAccount.version + 1,
                updated_at=now,
            ).execution_options(synchronize_session=False))
            if changed.rowcount != 1:
                raise ValueError("账户状态已变化，请重试资金操作")
            session.add(PaperLedgerEntry(
                id=str(uuid4()),
                account_id=account_id,
                idempotency_key=idempotency_key,
                event_type=event_type,
                reference_id=client_transaction_id,
                amount=signed_amount,
                balance_after=new_balance,
                created_at=now,
            ))
            session.flush()
            return {
                "account_id": account_id,
                "transaction_id": client_transaction_id.strip(),
                "event_type": event_type,
                "amount": str(value),
                "cash_balance": str(new_balance),
                "idempotent_replay": False,
            }
