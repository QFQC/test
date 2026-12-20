"""Paper-account binding and fail-closed rollout execution monitoring."""
from __future__ import annotations

from sqlalchemy import text

from ashare.database import SessionLocal
from ashare.ml.model_lifecycle import rollback_champion


def bind_rollout_account(*, owner_id: str, pool_id: str, horizon_days: int, account_id: str) -> None:
    """Bind an already-owned paper account to one exact model rollout."""
    if not owner_id or len(pool_id) != 16 or not account_id or horizon_days <= 0:
        raise ValueError("rollout/account identity is invalid")
    with SessionLocal() as session, session.begin():
        owned = session.execute(text("""
            SELECT 1 FROM app_user_paper_accounts
            WHERE user_id=:owner AND account_id=:account
        """), {"owner": str(owner_id), "account": account_id}).first()
        if owned is None:
            raise ValueError("paper account is not owned by rollout owner")
        lifecycle = session.execute(text("""
            SELECT 1 FROM ml_stock_pool_model_lifecycle
            WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            FOR UPDATE
        """), {"owner": str(owner_id), "pool": pool_id, "horizon": horizon_days}).first()
        if lifecycle is None:
            raise ValueError("model lifecycle must exist before account binding")
        existing = session.execute(text("""
            SELECT account_id FROM ml_stock_pool_rollout_accounts
            WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            FOR UPDATE
        """), {"owner": str(owner_id), "pool": pool_id,
               "horizon": horizon_days}).scalar_one_or_none()
        if existing is not None:
            if existing != account_id:
                raise ValueError("rollout is already bound to another paper account")
            return
        session.execute(text("""
            INSERT INTO ml_stock_pool_rollout_accounts
              (owner_id,pool_id,horizon_days,account_id)
            VALUES (:owner,:pool,:horizon,:account)
        """), {"owner": str(owner_id), "pool": pool_id,
               "horizon": horizon_days, "account": account_id})


def assess_rollout_execution(*, account_status: str | None, order_count: int,
                             rejected_count: int, fill_count: int,
                             invalid_fee_count: int) -> tuple[bool, str]:
    """Assess only execution integrity; never infer portfolio profitability."""
    if account_status != "active":
        return False, "绑定的模拟账户不存在或已停用"
    if min(order_count, rejected_count, fill_count, invalid_fee_count) < 0:
        return False, "模拟交易监控数据无效"
    if order_count >= 10 and rejected_count / order_count > 0.25:
        return False, "模拟订单拒绝率超过 25%"
    if invalid_fee_count:
        return False, "模拟成交费用记录异常"
    return True, "模拟执行完整性检查通过"


def monitor_model_rollouts() -> dict:
    """Rollback unsafe shadow rollouts using their explicitly bound paper account.

    Promotion is intentionally not inferred from fills: this project does not yet
    persist a verified daily portfolio-equity series for the rollout account.
    """
    rolled_back = 0
    monitored = 0
    with SessionLocal() as session:
        rollouts = session.execute(text("""
            SELECT l.owner_id,l.pool_id,l.horizon_days,l.candidate_version_id,
                   b.account_id,a.status AS account_status
            FROM ml_stock_pool_model_lifecycle l
            LEFT JOIN ml_stock_pool_rollout_accounts b
              ON b.owner_id=l.owner_id AND b.pool_id=l.pool_id
             AND b.horizon_days=l.horizon_days
            LEFT JOIN paper_accounts a ON a.id=b.account_id
            WHERE l.rollout_state='shadow'
            ORDER BY l.owner_id,l.pool_id,l.horizon_days
        """)).mappings().all()
        for rollout in rollouts:
            monitored += 1
            account_id = rollout["account_id"]
            stats = {"order_count": 0, "rejected_count": 0,
                     "fill_count": 0, "invalid_fee_count": 0}
            if account_id:
                row = session.execute(text("""
                    SELECT
                      (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account) AS order_count,
                      (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account AND status='rejected') AS rejected_count,
                      (SELECT COUNT(*) FROM paper_fills WHERE account_id=:account) AS fill_count,
                      (SELECT COUNT(*) FROM paper_fills WHERE account_id=:account AND
                        (commission<0 OR stamp_duty<0 OR transfer_fee<0 OR slippage<0)) AS invalid_fee_count
                """), {"account": account_id}).mappings().one()
                stats = {key: int(row[key] or 0) for key in stats}
            healthy, reason = assess_rollout_execution(
                account_status=rollout["account_status"],
                **stats,
            )
            if not healthy:
                rollback_champion(
                    session,
                    owner_id=str(rollout["owner_id"]),
                    pool_id=rollout["pool_id"],
                    horizon_days=int(rollout["horizon_days"]),
                    reason=f"自动灰度监控失败：{reason}",
                    idempotency_key=f"monitor-rollback:{rollout['candidate_version_id']}:{reason}",
                )
                session.commit()
                rolled_back += 1
    return {"monitored": monitored, "rolled_back": rolled_back}
