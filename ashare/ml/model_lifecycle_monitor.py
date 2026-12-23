"""Paper-account binding and verified shadow-rollout monitoring."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ashare.database import SessionLocal, now_shanghai_naive
from ashare.ml.model_lifecycle import (
    MAX_DRAWDOWN,
    MIN_CLOSED_TRADES,
    MIN_SHARPE,
    PROMOTION_OBSERVATION_MIN_NAV_DAYS,
    complete_shadow_rollout,
    rollback_champion,
)
MAX_PROMOTION_OBSERVATION_DAYS = 60

_ROLLOUT_COUNTER_FIELDS = (
    "order_count", "rejected_count", "fill_count", "invalid_fee_count",
    "unattributed_order_count", "cash_movement_count",
)


def _strict_rollout_count(value, field: str) -> int:
    """Accept only canonical nonnegative SQL COUNT integers within BIGINT range."""
    if type(value) is not int or value < 0 or value > 2**63 - 1:
        raise ValueError(f"invalid persisted rollout execution counter: {field}")
    return value


def _rollout_execution_counters(row) -> dict:
    counters = {}
    for key in _ROLLOUT_COUNTER_FIELDS:
        counters[key] = _strict_rollout_count(row[key], key)
    return counters



from ashare.ml.model_lifecycle_nav import (
    load_rollout_nav_metrics,
    persist_rollout_nav,
)


def bind_rollout_account(*, owner_id: str, pool_id: str, horizon_days: int, account_id: str) -> None:
    """Bind a dedicated paper account to one immutable candidate version."""
    if (not isinstance(owner_id, str) or not owner_id.strip()
            or not isinstance(pool_id, str) or len(pool_id) != 16
            or not isinstance(account_id, str) or not account_id.strip()
            or type(horizon_days) is not int or not 1 <= horizon_days <= 60):
        raise ValueError("rollout/account identity is invalid")
    with SessionLocal() as session, session.begin():
        owned = session.execute(text("""
            SELECT a.status,a.last_execution_date,a.initial_cash,
                   a.cash_balance,a.reserved_cash
            FROM app_user_paper_accounts u
            JOIN paper_accounts a ON a.id=u.account_id
            WHERE u.user_id=:owner AND u.account_id=:account
            FOR UPDATE
        """), {"owner": str(owner_id), "account": account_id}).mappings().one_or_none()
        if owned is None:
            raise ValueError("paper account is not owned by rollout owner")
        if owned["status"] != "active":
            raise ValueError("灰度模拟账户必须处于 active 状态")
        if owned["last_execution_date"] is not None:
            raise ValueError("灰度模拟账户必须是从未执行过的全新账户")
        try:
            initial_cash = Decimal(str(owned["initial_cash"]))
            cash_balance = Decimal(str(owned["cash_balance"]))
            reserved_cash = Decimal(str(owned["reserved_cash"]))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("灰度模拟账户现金或预留资金状态无效") from exc
        if (not initial_cash.is_finite() or not cash_balance.is_finite()
                or not reserved_cash.is_finite()
                or initial_cash <= 0 or cash_balance != initial_cash
                or reserved_cash != 0):
            raise ValueError("灰度模拟账户现金或预留资金状态不干净")
        lifecycle = session.execute(text("""
            SELECT candidate_version_id,champion_version_id,rollout_started_at
            FROM ml_stock_pool_model_lifecycle
            WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
              AND rollout_state='shadow'
            FOR UPDATE
        """), {"owner": str(owner_id), "pool": pool_id,
               "horizon": horizon_days}).mappings().one_or_none()
        if lifecycle is None or lifecycle["candidate_version_id"] is None:
            raise ValueError("active shadow candidate must exist before account binding")
        candidate_id = int(lifecycle["candidate_version_id"])

        def _ensure_paired_comparison(common_start_date):
            # First champion has no incumbent and intentionally has no paired
            # run. Otherwise provisioning is in this same transaction as the
            # rollout binding, so a failed baseline setup rolls both back.
            if lifecycle.get("champion_version_id") is None:
                return None
            if not isinstance(common_start_date, date):
                raise ValueError("paired comparison 缺少有效的共同开始日")
            from ashare.ml.model_lifecycle_comparison import provision_paired_comparison_run
            return provision_paired_comparison_run(
                session,
                owner_id=str(owner_id),
                pool_id=pool_id,
                horizon_days=horizon_days,
                candidate_version_id=candidate_id,
                candidate_account_id=account_id,
                common_start_date=common_start_date,
            )

        existing = session.execute(text("""
            SELECT account_id FROM ml_stock_pool_rollout_accounts
            WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
              AND candidate_version_id=:candidate
            FOR UPDATE
        """), {"owner": str(owner_id), "pool": pool_id,
               "horizon": horizon_days, "candidate": candidate_id}).mappings().one_or_none()
        if existing is not None:
            if existing["account_id"] != account_id:
                raise ValueError("candidate is already bound to another paper account")
            started_at = lifecycle.get("rollout_started_at")
            if lifecycle.get("champion_version_id") is not None:
                if started_at is None:
                    raise ValueError("paired comparison 灰度开始时间缺失，拒绝恢复")
                _ensure_paired_comparison(started_at.date())
            return
        account_use = session.execute(text("""
            SELECT id FROM ml_stock_pool_rollout_accounts
            WHERE account_id=:account LIMIT 1 FOR UPDATE
        """), {"account": account_id}).mappings().one_or_none()
        if account_use is not None:
            raise ValueError("专用模拟账户已用于其他候选版本，必须创建新账户")
        prior_activity = session.execute(text("""
            SELECT
              (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account) AS orders,
              (SELECT COUNT(*) FROM paper_fills WHERE account_id=:account) AS fills,
              (SELECT COUNT(*) FROM paper_positions WHERE account_id=:account) AS positions,
              (SELECT COUNT(*) FROM paper_ledger_entries WHERE account_id=:account
                 AND COALESCE(idempotency_key,'')<>CONCAT('account-opening:',:account)) AS cash_movements,
              (SELECT COUNT(*) FROM paper_ledger_entries WHERE account_id=:account
                 AND event_type='deposit'
                 AND idempotency_key=CONCAT('account-opening:',:account)
                 AND amount=:initial_cash AND balance_after=:initial_cash) AS opening_ledger_count
        """), {"account": account_id, "initial_cash": initial_cash}).mappings().one()
        if (int(prior_activity["orders"] or 0) or int(prior_activity["fills"] or 0)
                or int(prior_activity["positions"] or 0)
                or int(prior_activity["cash_movements"] or 0)
                or int(prior_activity["opening_ledger_count"] or 0) != 1):
            raise ValueError("灰度模拟账户必须是账本完整且无历史订单和成交的专用账户")
        candidate = session.execute(text("""
            SELECT artifact_path,artifact_sha256 FROM ml_stock_pool_model_versions
            WHERE id=:candidate AND owner_id=:owner AND pool_id=:pool
              AND horizon_days=:horizon AND state='candidate'
        """), {"candidate": candidate_id, "owner": str(owner_id),
               "pool": pool_id, "horizon": horizon_days}).mappings().one_or_none()
        if candidate is None:
            raise ValueError("shadow candidate artifact is unavailable")
        from ashare.ml.artifact_store import load_model_artifact
        candidate_model = load_model_artifact(
            candidate["artifact_path"], candidate["artifact_sha256"]
        )
        market_source = candidate_model.get("data_source", "baostock")
        adjust_type = candidate_model.get("adjust_type", "qfq")
        if (not isinstance(market_source, str) or not market_source.strip()
                or not isinstance(adjust_type, str)
                or adjust_type not in {"qfq", "hfq", "none"}):
            raise ValueError("candidate market data source or adjustment type is invalid")
        try:
            session.execute(text("""
                INSERT INTO ml_stock_pool_rollout_accounts
                  (owner_id,pool_id,horizon_days,candidate_version_id,account_id,
                   market_source,adjust_type)
                VALUES (:owner,:pool,:horizon,:candidate,:account,:source,:adjust_type)
            """), {"owner": str(owner_id), "pool": pool_id,
                   "horizon": horizon_days, "candidate": candidate_id,
                   "account": account_id, "source": market_source,
                   "adjust_type": adjust_type})
        except IntegrityError as exc:
            raise ValueError("候选或专用模拟账户已被并发绑定，请刷新后重试") from exc
        started_at = now_shanghai_naive()
        session.execute(text("""
            UPDATE ml_stock_pool_model_lifecycle
            SET rollout_started_at=:started_at,version=version+1
            WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
              AND candidate_version_id=:candidate AND rollout_state='shadow'
        """), {"owner": str(owner_id), "pool": pool_id,
               "horizon": horizon_days, "candidate": candidate_id,
               "started_at": started_at})
        _ensure_paired_comparison(started_at.date())



def _cancel_candidate_pending_orders(*, account_id: str | None,
                                     candidate_version_id: int | None,
                                     created_before=None) -> dict:
    """Release all unexecuted candidate orders after promotion or rollback."""
    if candidate_version_id is None:
        return {"cancelled": 0, "failed": 0}
    if (type(candidate_version_id) is not int
            or not 1 <= candidate_version_id <= 2**63 - 1):
        return {"cancelled": 0, "failed": 1}
    if not isinstance(account_id, str) or not account_id.strip():
        # A known candidate without its bound account cannot be proven clean.
        # Report a cleanup failure so promotion/rollback observability remains
        # fail-closed instead of silently treating missing identity as success.
        return {"cancelled": 0, "failed": 1}
    from ashare.paper_trading.service import cancel_order

    with SessionLocal() as session:
        paired_binding = session.execute(text("""
            SELECT comparison_run_id,role,model_version_id
            FROM ml_stock_pool_paired_comparison_accounts
            WHERE account_id=:account
        """), {"account": account_id}).mappings().one_or_none()
        if paired_binding is not None:
            comparison_run_id = paired_binding["comparison_run_id"]
            bound_model_version_id = paired_binding["model_version_id"]
            if (paired_binding["role"] != "candidate"
                    or type(comparison_run_id) is not int
                    or not 1 <= comparison_run_id <= 2**63 - 1
                    or type(bound_model_version_id) is not int
                    or bound_model_version_id != candidate_version_id):
                return {"cancelled": 0, "failed": 1}
            order_tag = (
                f"stock-pool-pair:{comparison_run_id}:"
                f"candidate:{candidate_version_id};%"
            )
        else:
            order_tag = f"stock-pool-model:{candidate_version_id};%"
        statement = """
            SELECT id FROM paper_orders
            WHERE account_id=:account AND reason LIKE :tag
              AND status IN ('pending','partially_filled')
        """
        params = {"account": account_id, "tag": order_tag}
        if created_before is not None:
            statement += " AND created_at<=:created_before"
            params["created_before"] = created_before
        statement += " ORDER BY created_at,id"
        order_ids = session.execute(text(statement), params).scalars().all()
    cancelled = 0
    failed = 0
    for order_id in order_ids:
        try:
            if paired_binding is not None:
                result = cancel_order(
                    str(order_id),
                    paired_comparison_run_id=paired_binding["comparison_run_id"],
                    paired_comparison_role=paired_binding["role"],
                    paired_model_version_id=paired_binding["model_version_id"],
                    allow_ended_paired_cleanup=True,
                )
            else:
                result = cancel_order(str(order_id))
            if result is not None and result.get("status") == "cancelled":
                cancelled += 1
            else:
                failed += 1
        except Exception:
            failed += 1
    return {"cancelled": cancelled, "failed": failed}


def _cancel_all_pending_account_orders(account_id: str) -> dict:
    """Cancel legacy pending orders when a rollout binding has no candidate ID."""
    from ashare.paper_trading.service import cancel_order

    with SessionLocal() as session:
        paired_binding = session.execute(text("""
            SELECT comparison_run_id,role,model_version_id
            FROM ml_stock_pool_paired_comparison_accounts
            WHERE account_id=:account
        """), {"account": account_id}).mappings().one_or_none()
        if paired_binding is not None:
            comparison_run_id = paired_binding["comparison_run_id"]
            model_version_id = paired_binding["model_version_id"]
            if (
                paired_binding["role"] not in {"candidate", "incumbent"}
                or type(comparison_run_id) is not int
                or not 1 <= comparison_run_id <= 2**63 - 1
                or type(model_version_id) is not int
                or not 1 <= model_version_id <= 2**63 - 1
            ):
                return {"cancelled": 0, "failed": 1}
        order_ids = session.execute(text("""
            SELECT id FROM paper_orders
            WHERE account_id=:account AND status IN ('pending','partially_filled')
            ORDER BY created_at,id
        """), {"account": account_id}).scalars().all()
    cancelled = 0
    failed = 0
    for order_id in order_ids:
        try:
            if paired_binding is not None:
                result = cancel_order(
                    str(order_id),
                    paired_comparison_run_id=paired_binding["comparison_run_id"],
                    paired_comparison_role=paired_binding["role"],
                    paired_model_version_id=paired_binding["model_version_id"],
                    allow_ended_paired_cleanup=True,
                )
            else:
                result = cancel_order(str(order_id))
            if result is not None and result.get("status") == "cancelled":
                cancelled += 1
            else:
                failed += 1
        except Exception:
            failed += 1
    return {"cancelled": cancelled, "failed": failed}


def _cancel_ended_rollout_pending_orders() -> dict:
    """Retry cancellation of tagged orders left behind by a completed rollout."""
    with SessionLocal() as session:
        ended = session.execute(text("""
            SELECT b.account_id,b.candidate_version_id
            FROM ml_stock_pool_rollout_accounts b
            LEFT JOIN ml_stock_pool_model_lifecycle l
              ON l.owner_id=b.owner_id AND l.pool_id=b.pool_id
             AND l.horizon_days=b.horizon_days
            WHERE (
                (b.candidate_version_id IS NULL AND EXISTS (
                    SELECT 1 FROM paper_orders o
                    WHERE o.account_id=b.account_id
                      AND o.status IN ('pending','partially_filled')
                ))
                OR
                (b.candidate_version_id IS NOT NULL
                 AND (l.owner_id IS NULL OR NOT (
                      (l.rollout_state='shadow'
                       AND l.candidate_version_id=b.candidate_version_id)
                      OR
                      (l.rollout_state='active'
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
                 ))
                 AND EXISTS (
                    SELECT 1 FROM paper_orders o
                    WHERE o.account_id=b.account_id
                      AND o.status IN ('pending','partially_filled')
                 ))
            )
            ORDER BY b.created_at,b.id
        """)).mappings().all()
    cancelled = 0
    failed = 0
    for binding in ended:
        # Rollout accounts are dedicated and cannot be reused across
        # candidates, so every remaining pending order is stale or suspect.
        result = _cancel_all_pending_account_orders(binding["account_id"])
        cancelled += int(result.get("cancelled", 0))
        failed += int(result.get("failed", 0))

    with SessionLocal() as session:
        ended_paired = session.execute(text("""
            SELECT DISTINCT p.account_id
            FROM ml_stock_pool_paired_comparison_accounts p
            JOIN ml_stock_pool_paired_comparison_runs r
              ON r.id=p.comparison_run_id
            LEFT JOIN ml_stock_pool_model_lifecycle l
              ON l.owner_id=r.owner_id AND l.pool_id=r.pool_id
             AND l.horizon_days=r.horizon_days
            WHERE EXISTS (
                SELECT 1 FROM paper_orders o
                WHERE o.account_id=p.account_id
                  AND o.status IN ('pending','partially_filled')
            )
              AND (
                r.status NOT IN ('preparing','running')
                OR l.owner_id IS NULL
                OR COALESCE((
                    (l.rollout_state='shadow'
                     AND l.candidate_version_id=r.candidate_version_id
                     AND l.champion_version_id=r.incumbent_version_id)
                    OR
                    (l.rollout_state='active'
                     AND l.champion_version_id=r.candidate_version_id
                     AND l.previous_version_id=r.incumbent_version_id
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
                ),0)=0
              )
            ORDER BY p.account_id
        """)).scalars().all()
    for account_id in ended_paired:
        result = _cancel_all_pending_account_orders(account_id)
        cancelled += int(result.get("cancelled", 0))
        failed += int(result.get("failed", 0))
    return {"cancelled": cancelled, "failed": failed}


def assess_rollout_execution(*, account_status: str | None, order_count: int,
                             rejected_count: int, fill_count: int,
                             invalid_fee_count: int, unattributed_order_count: int = 0,
                             cash_movement_count: int = 0,
                             reconciliation_failed: int = 0,
                             stale_pre_promotion_fill_count: int = 0,
                             stale_pre_promotion_pending_count: int = 0) -> tuple[bool, str]:
    """Assess only execution integrity; never infer portfolio profitability."""
    if account_status != "active":
        return False, "绑定的模拟账户不存在或已停用"
    counters = (
        order_count, rejected_count, fill_count, invalid_fee_count,
        unattributed_order_count, cash_movement_count, reconciliation_failed,
        stale_pre_promotion_fill_count, stale_pre_promotion_pending_count,
    )
    if any(
        isinstance(value, bool) or not isinstance(value, int)
        or value < 0 or value > 2**63 - 1
        for value in counters
    ):
        return False, "模拟交易监控数据无效"
    if rejected_count > order_count:
        return False, "模拟交易拒绝订单数超过订单总数"
    if fill_count > 0 and order_count == 0:
        return False, "存在成交记录但灰度期没有对应订单"
    if order_count > 0 and rejected_count == order_count and fill_count > 0:
        return False, "灰度期全部订单均被拒绝但仍存在成交记录"
    if unattributed_order_count:
        return False, "灰度账户出现未标记候选模型版本的订单"
    if cash_movement_count:
        return False, "灰度期间出现额外资金存取，净值收益不可归因"
    if reconciliation_failed:
        return False, "模拟账户账本、订单、成交或持仓对账失败"
    if stale_pre_promotion_fill_count:
        return False, "晋级前候选挂单在晋级后发生成交"
    if stale_pre_promotion_pending_count:
        return False, "晋级前候选挂单未能全部撤销"
    if order_count >= 10 and rejected_count * 4 > order_count:
        return False, "模拟订单拒绝率超过 25%"
    if invalid_fee_count:
        return False, "模拟成交费用记录异常"
    return True, "模拟执行完整性检查通过"


def _load_shadow_paired_non_regression(
    session, *, owner_id: str, pool_id: str, horizon_days: int,
    candidate_version_id: int, incumbent_version_id: int | None,
    candidate_account_id: str, through_trade_date,
) -> dict:
    """Load the incumbent comparison required before promoting a non-first champion."""
    if incumbent_version_id is None:
        return {"required": False, "ready": True}
    binding = session.execute(text("""
        SELECT r.id,r.incumbent_version_id,r.status,l.champion_version_id
        FROM ml_stock_pool_paired_comparison_runs r
        JOIN ml_stock_pool_paired_comparison_accounts b
          ON b.comparison_run_id=r.id
        JOIN ml_stock_pool_paired_comparison_accounts i
          ON i.comparison_run_id=r.id AND i.role='incumbent'
         AND i.model_version_id=r.incumbent_version_id
         AND i.account_id<>b.account_id
        JOIN ml_stock_pool_model_lifecycle l
          ON l.owner_id=r.owner_id AND l.pool_id=r.pool_id
         AND l.horizon_days=r.horizon_days
        WHERE r.owner_id=:owner AND r.pool_id=:pool AND r.horizon_days=:horizon
          AND r.candidate_version_id=:candidate
          AND l.rollout_state='shadow' AND l.candidate_version_id=:candidate
          AND b.role='candidate' AND b.model_version_id=:candidate
          AND b.account_id=:account
        ORDER BY r.id DESC LIMIT 1
    """), {
        "owner": owner_id, "pool": pool_id, "horizon": horizon_days,
        "candidate": candidate_version_id, "account": candidate_account_id,
    }).mappings().one_or_none()
    if (binding is None
            or int(binding["incumbent_version_id"]) != int(incumbent_version_id)
            or int(binding["champion_version_id"] or 0) != int(incumbent_version_id)):
        raise ValueError("候选 incumbent 指针与双账户同期对照运行不一致")
    if binding["status"] == "preparing":
        return {
            "required": True, "ready": False,
            "comparison_run_id": int(binding["id"]),
            "observation_days": 0,
        }
    if binding["status"] not in {"running", "completed"}:
        raise ValueError("shadow paired comparison run 已失败、暂停或回滚")
    run_id = int(binding["id"])
    observation_count = session.execute(text("""
        SELECT COUNT(*) FROM ml_stock_pool_paired_comparison_nav
        WHERE comparison_run_id=:run AND trade_date<=:through_date
    """), {"run": run_id, "through_date": through_trade_date}).scalar_one()
    if int(observation_count or 0) < 20:
        return {
            "required": True, "ready": False,
            "comparison_run_id": run_id,
            "observation_days": int(observation_count or 0),
        }
    from ashare.ml.model_lifecycle_comparison import load_paired_comparison_metrics
    metrics = load_paired_comparison_metrics(
        session, comparison_run_id=run_id,
        through_trade_date=through_trade_date,
        minimum_observations=20,
    )
    return {
        "required": True, "ready": True,
        "comparison_run_id": run_id,
        "observation_days": metrics["relative_gate"]["observation_days"],
        "relative_gate": metrics["relative_gate"],
        "candidate_metrics": metrics["candidate_metrics"],
        "incumbent_metrics": metrics["incumbent_metrics"],
        "through_trade_date": through_trade_date.isoformat(),
    }




def _mark_candidate_paired_run_terminal(
    session, *, owner_id: str, pool_id: str, horizon_days: int,
    candidate_version_id: int, status: str,
) -> int | None:
    if status not in {"completed", "rolled_back", "failed"}:
        raise ValueError("paired comparison terminal status 无效")
    run_id = session.execute(text("""
        SELECT id FROM ml_stock_pool_paired_comparison_runs
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
          AND candidate_version_id=:candidate
        FOR UPDATE
    """), {
        "owner": str(owner_id), "pool": pool_id,
        "horizon": horizon_days, "candidate": candidate_version_id,
    }).scalar_one_or_none()
    if run_id is None:
        return None
    session.execute(text("""
        UPDATE ml_stock_pool_paired_comparison_runs
        SET status=:status,updated_at=:updated_at
        WHERE id=:run AND status IN ('preparing','running')
    """), {
        "status": status, "updated_at": now_shanghai_naive(),
        "run": int(run_id),
    })
    return int(run_id)


def _load_promoted_paired_non_regression(
    session, *, owner_id: str, pool_id: str, horizon_days: int,
    champion_version_id: int, previous_version_id: int,
    candidate_account_id: str, through_trade_date,
) -> dict:
    """Load the same paired run through post-promotion observation completion."""
    binding = session.execute(text("""
        SELECT r.id,r.incumbent_version_id,r.status
        FROM ml_stock_pool_paired_comparison_runs r
        JOIN ml_stock_pool_model_lifecycle l
          ON l.owner_id=r.owner_id AND l.pool_id=r.pool_id
         AND l.horizon_days=r.horizon_days
        JOIN ml_stock_pool_paired_comparison_accounts c
          ON c.comparison_run_id=r.id AND c.role='candidate'
         AND c.model_version_id=r.candidate_version_id
        JOIN ml_stock_pool_paired_comparison_accounts i
          ON i.comparison_run_id=r.id AND i.role='incumbent'
         AND i.model_version_id=r.incumbent_version_id
        WHERE r.owner_id=:owner AND r.pool_id=:pool AND r.horizon_days=:horizon
          AND r.candidate_version_id=:champion
          AND r.incumbent_version_id=:previous
          AND c.account_id=:candidate_account
          AND l.rollout_state='active'
          AND l.champion_version_id=:champion
          AND l.previous_version_id=:previous
        ORDER BY r.id DESC LIMIT 1
        FOR UPDATE
    """), {
        "owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
        "champion": champion_version_id, "previous": previous_version_id,
        "candidate_account": candidate_account_id,
    }).mappings().one_or_none()
    if binding is None:
        raise ValueError("晋级后观察缺少与当前 champion/previous 指针匹配的 paired run")
    if binding["status"] == "preparing":
        return {"required": True, "ready": False, "comparison_run_id": int(binding["id"])}
    if binding["status"] not in {"running", "completed"}:
        raise ValueError("晋级后 paired comparison 已失败或回滚")
    run_id = int(binding["id"])
    count = session.execute(text("""
        SELECT COUNT(*) FROM ml_stock_pool_paired_comparison_nav
        WHERE comparison_run_id=:run AND trade_date<=:through_date
    """), {"run": run_id, "through_date": through_trade_date}).scalar_one()
    if int(count or 0) < PROMOTION_OBSERVATION_MIN_NAV_DAYS:
        return {
            "required": True, "ready": False,
            "comparison_run_id": run_id,
            "observation_days": int(count or 0),
        }
    from ashare.ml.model_lifecycle_comparison import load_paired_comparison_metrics
    metrics = load_paired_comparison_metrics(
        session, comparison_run_id=run_id,
        through_trade_date=through_trade_date,
        minimum_observations=PROMOTION_OBSERVATION_MIN_NAV_DAYS,
    )
    return {
        "required": True, "ready": True,
        "comparison_run_id": run_id,
        "observation_days": metrics["relative_gate"]["observation_days"],
        "relative_gate": metrics["relative_gate"],
        "candidate_metrics": metrics["candidate_metrics"],
        "incumbent_metrics": metrics["incumbent_metrics"],
        "through_trade_date": through_trade_date.isoformat(),
    }


def monitor_model_rollouts() -> dict:
    """Persist daily NAV and promote only on verified risk/return evidence."""
    rolled_back = 0
    promoted = 0
    monitored = 0
    cleanup = _cancel_ended_rollout_pending_orders()
    cancelled_orders = cleanup["cancelled"]
    cancellation_failures = cleanup["failed"]
    session = SessionLocal()
    try:
        rollouts = session.execute(text("""
            SELECT l.owner_id,l.pool_id,l.horizon_days,l.candidate_version_id,
                   l.champion_version_id,l.rollout_started_at,
                   b.account_id,b.market_source,b.adjust_type,
                   a.status AS account_status
            FROM ml_stock_pool_model_lifecycle l
            LEFT JOIN ml_stock_pool_rollout_accounts b
              ON b.owner_id=l.owner_id AND b.pool_id=l.pool_id
             AND b.horizon_days=l.horizon_days
             AND b.candidate_version_id=l.candidate_version_id
            LEFT JOIN paper_accounts a ON a.id=b.account_id
            WHERE l.rollout_state='shadow'
            ORDER BY l.owner_id,l.pool_id,l.horizon_days
        """)).mappings().all()
        for rollout in rollouts:
            monitored += 1
            owner_id = str(rollout["owner_id"])
            pool_id = rollout["pool_id"]
            horizon_days = int(rollout["horizon_days"])
            candidate_id = rollout["candidate_version_id"]
            account_id = rollout["account_id"]
            if candidate_id is None:
                rollback_result = rollback_champion(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                    reason="自动灰度监控失败：shadow 生命周期缺少候选版本",
                    idempotency_key=f"nav-fail-closed:{pool_id}:{horizon_days}:missing-candidate",
                    expected_candidate_version_id=-1,
                )
                session.commit()
                if rollback_result.get("stale"):
                    continue
                rolled_back += 1
                continue
            locked_candidate = session.execute(text("""
                SELECT candidate_version_id FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                  AND rollout_state='shadow'
                FOR UPDATE
            """), {"owner": owner_id, "pool": pool_id,
                   "horizon": horizon_days}).scalar_one_or_none()
            if locked_candidate is None or int(locked_candidate) != int(candidate_id):
                session.commit()
                continue
            started_at = rollout["rollout_started_at"]
            if started_at is None or started_at > now_shanghai_naive() + timedelta(minutes=5):
                start_error = (
                    "灰度开始时间缺失" if started_at is None
                    else "灰度开始时间位于未来"
                )
                rollback_result = rollback_champion(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                    reason=f"自动灰度监控失败：{start_error}",
                    idempotency_key=f"nav-fail-closed:{candidate_id}:invalid-start",
                    expected_candidate_version_id=int(candidate_id),
                )
                if (not rollback_result.get("stale")
                        and rollout["champion_version_id"] is not None):
                    _mark_candidate_paired_run_terminal(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        candidate_version_id=int(candidate_id), status="failed",
                    )
                session.commit()
                if rollback_result.get("stale"):
                    continue
                cancellation = _cancel_candidate_pending_orders(
                    account_id=account_id, candidate_version_id=candidate_id,
                )
                cancelled_orders += cancellation["cancelled"]
                cancellation_failures += cancellation["failed"]
                if rollout["champion_version_id"] is not None:
                    paired_cleanup = _cancel_ended_rollout_pending_orders()
                    cancelled_orders += paired_cleanup["cancelled"]
                    cancellation_failures += paired_cleanup["failed"]
                rolled_back += 1
                continue
            if not account_id:
                age = now_shanghai_naive() - started_at
                if age < timedelta(hours=24):
                    session.commit()
                    continue
            stats = {"order_count": 0, "rejected_count": 0,
                     "fill_count": 0, "invalid_fee_count": 0,
                     "unattributed_order_count": 0, "cash_movement_count": 0,
                     "reconciliation_failed": 0}
            if account_id:
                start_date = started_at.date() if hasattr(started_at, "date") else started_at
                tag = f"stock-pool-model:{rollout['candidate_version_id']};%"
                row = session.execute(text("""
                    SELECT
                      (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account
                         AND created_at>=:started_at) AS order_count,
                      (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account
                         AND created_at>=:started_at AND status='rejected') AS rejected_count,
                      (SELECT COUNT(*) FROM paper_fills WHERE account_id=:account
                         AND trade_date>=:start_date) AS fill_count,
                      (SELECT COUNT(*) FROM paper_fills WHERE account_id=:account
                         AND trade_date>=:start_date
                         AND (commission<0 OR stamp_duty<0 OR transfer_fee<0 OR slippage<0)) AS invalid_fee_count,
                      (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account
                         AND COALESCE(reason,'') NOT LIKE :tag) AS unattributed_order_count,
                      (SELECT COUNT(*) FROM paper_ledger_entries WHERE account_id=:account
                         AND created_at>=:started_at AND event_type IN ('deposit','withdrawal')
                         AND COALESCE(idempotency_key,'')<>CONCAT('account-opening:',:account)) AS cash_movement_count
                """), {"account": account_id, "started_at": started_at,
                       "start_date": start_date, "tag": tag}).mappings().one()
                try:
                    stats = _rollout_execution_counters(row)
                except (KeyError, TypeError, ValueError):
                    # Malformed persisted counters are execution-integrity
                    # failures and must enter the normal rollback path.
                    stats = {key: 0 for key in _ROLLOUT_COUNTER_FIELDS}
                    stats["reconciliation_failed"] = 1
                try:
                    from ashare.paper_trading.service import reconcile_paper_account
                    reconciliation = reconcile_paper_account(account_id)
                    stats["reconciliation_failed"] = max(
                        stats.get("reconciliation_failed", 0),
                        int(reconciliation is None
                            or reconciliation.get("promotion_eligible") is not True),
                    )
                except Exception:
                    stats["reconciliation_failed"] = 1
            healthy, reason = assess_rollout_execution(
                account_status=rollout["account_status"], **stats,
            )
            if not healthy:
                rollback_result = rollback_champion(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                    reason=f"自动灰度监控失败：{reason}",
                    idempotency_key=f"monitor-rollback:{candidate_id}:{reason}",
                    expected_candidate_version_id=int(candidate_id),
                )
                if (not rollback_result.get("stale")
                        and rollout["champion_version_id"] is not None):
                    _mark_candidate_paired_run_terminal(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        candidate_version_id=int(candidate_id), status="rolled_back",
                    )
                session.commit()
                if rollback_result.get("stale"):
                    continue
                cancellation = _cancel_candidate_pending_orders(
                    account_id=account_id, candidate_version_id=candidate_id,
                )
                cancelled_orders += cancellation["cancelled"]
                cancellation_failures += cancellation["failed"]
                if rollout["champion_version_id"] is not None:
                    paired_cleanup = _cancel_ended_rollout_pending_orders()
                    cancelled_orders += paired_cleanup["cancelled"]
                    cancellation_failures += paired_cleanup["failed"]
                rolled_back += 1
                continue
            try:
                if started_at is None:
                    raise ValueError("灰度开始时间缺失")
                from ashare.ml.model_lifecycle_runtime import load_shadow_candidate_model
                from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint
                candidate_model = load_shadow_candidate_model(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                )
                expected_fingerprint = stock_pool_pipeline_fingerprint(
                    horizon=horizon_days,
                    minimum_samples=int(candidate_model.get("minimum_samples", 1000)),
                    data_source=rollout["market_source"],
                    adjust_type=rollout["adjust_type"],
                )
                if (candidate_model.get("pipeline_fingerprint") != expected_fingerprint
                        or candidate_model.get("data_source", "baostock") != rollout["market_source"]
                        or candidate_model.get("adjust_type", "qfq") != rollout["adjust_type"]):
                    raise ValueError("候选模型部署流水线与灰度账户绑定契约不一致")
                if now_shanghai_naive() - started_at > timedelta(days=60):
                    raise ValueError("候选模型灰度超过 60 天仍未完成晋级")
                start_date = started_at.date() if hasattr(started_at, "date") else started_at
                now = now_shanghai_naive()
                # The current session is not considered complete until the
                # evening refresh/price-limit pipeline has had time to finish.
                latest_completed_date = (
                    now.date() if now.hour >= 20 else now.date() - timedelta(days=1)
                )
                if start_date > latest_completed_date:
                    session.commit()
                    continue
                trade_dates = session.execute(text("""
                    SELECT DISTINCT trade_date FROM trade_calendar
                    WHERE market='cn' AND is_open=1 AND trade_date>=:start_date
                      AND trade_date<=:latest_completed_date
                    ORDER BY trade_date
                """), {"start_date": start_date,
                       "latest_completed_date": latest_completed_date}).scalars().all()
                if not trade_dates:
                    raise ValueError("灰度期缺少交易日历")
                for trade_date in trade_dates:
                    persist_rollout_nav(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days, candidate_version_id=int(candidate_id),
                        account_id=account_id, trade_date=trade_date,
                        source=rollout["market_source"],
                        # NAV is always marked using raw, unadjusted close prices.
                        # The candidate's signal adjustment is stored separately.
                        adjust_type="none",
                    )
                nav_count = session.execute(text("""
                    SELECT COUNT(*) FROM ml_stock_pool_rollout_nav_snapshots
                    WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                      AND candidate_version_id=:candidate AND trade_date>=:start_date
                """), {"owner": owner_id, "pool": pool_id,
                       "horizon": horizon_days, "candidate": int(candidate_id),
                       "start_date": start_date}).scalar_one()
                if int(nav_count or 0) < PROMOTION_OBSERVATION_MIN_NAV_DAYS:
                    # The shadow rollout's 60-day deadline is enforced above
                    # against rollout_started_at. promoted_at belongs only to
                    # the post-promotion observer and is not defined here.
                    session.commit()
                    continue
                metrics = load_rollout_nav_metrics(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days, candidate_version_id=int(candidate_id),
                    start_date=start_date,
                )
                if metrics["closed_trades"] < MIN_CLOSED_TRADES:
                    session.commit()
                    continue
                observation = {
                    **metrics,
                    "data_quality_passed": True,
                    "execution_healthy": True,
                    "source": "verified_paper_ledger_and_daily_bars",
                    "mark_to_market": True,
                }
                if (metrics["net_return"] <= 0
                        or metrics["sharpe_ratio"] < MIN_SHARPE
                        or metrics["max_drawdown"] > MAX_DRAWDOWN):
                    rollback_result = rollback_champion(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        reason="自动灰度监控失败：净收益、Sharpe 或最大回撤未达标",
                        idempotency_key=f"nav-rollback:{candidate_id}:{metrics['observation_days']}",
                        expected_candidate_version_id=int(candidate_id),
                    )
                    if (not rollback_result.get("stale")
                            and rollout["champion_version_id"] is not None):
                        _mark_candidate_paired_run_terminal(
                            session, owner_id=owner_id, pool_id=pool_id,
                            horizon_days=horizon_days,
                            candidate_version_id=int(candidate_id), status="rolled_back",
                        )
                    session.commit()
                    if rollback_result.get("stale"):
                        continue
                    cancellation = _cancel_candidate_pending_orders(
                        account_id=account_id, candidate_version_id=candidate_id,
                    )
                    cancelled_orders += cancellation["cancelled"]
                    cancellation_failures += cancellation["failed"]
                    if rollout["champion_version_id"] is not None:
                        paired_cleanup = _cancel_ended_rollout_pending_orders()
                        cancelled_orders += paired_cleanup["cancelled"]
                        cancellation_failures += paired_cleanup["failed"]
                    rolled_back += 1
                    continue
                paired_observation = _load_shadow_paired_non_regression(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                    candidate_version_id=int(candidate_id),
                    incumbent_version_id=(
                        int(rollout["champion_version_id"])
                        if rollout["champion_version_id"] is not None else None
                    ),
                    candidate_account_id=account_id,
                    through_trade_date=trade_dates[-1],
                )
                if not paired_observation["ready"]:
                    # Candidate absolute gates may be ready before the paired
                    # baseline has 20 complete common trading days. Keep the
                    # shadow running; the existing 60-day deadline still applies.
                    session.commit()
                    continue
                if paired_observation["required"]:
                    observation["paired_comparison"] = {
                        "comparison_run_id": paired_observation["comparison_run_id"],
                        "candidate_version_id": int(candidate_id),
                        "incumbent_version_id": int(rollout["champion_version_id"]),
                        "through_trade_date": paired_observation["through_trade_date"],
                        "observation_days": paired_observation["observation_days"],
                        "relative_gate": paired_observation["relative_gate"],
                        "candidate_metrics": paired_observation["candidate_metrics"],
                        "incumbent_metrics": paired_observation["incumbent_metrics"],
                    }
                    if paired_observation["relative_gate"].get("passed") is not True:
                        regressions = paired_observation["relative_gate"].get("regressions", [])
                        rollback_result = rollback_champion(
                            session, owner_id=owner_id, pool_id=pool_id,
                            horizon_days=horizon_days,
                            reason=(
                                "自动灰度同期 incumbent 对照退化："
                                + ",".join(regressions or ["配对非退化证据未通过"])
                            ),
                            idempotency_key=(
                                f"paired-non-regression-rollback:{candidate_id}:"
                                f"{paired_observation['comparison_run_id']}"
                            ),
                            expected_candidate_version_id=int(candidate_id),
                        )
                        if not rollback_result.get("stale"):
                            _mark_candidate_paired_run_terminal(
                                session, owner_id=owner_id, pool_id=pool_id,
                                horizon_days=horizon_days,
                                candidate_version_id=int(candidate_id), status="rolled_back",
                            )
                        session.commit()
                        if rollback_result.get("stale"):
                            continue
                        cancellation = _cancel_candidate_pending_orders(
                            account_id=account_id, candidate_version_id=candidate_id,
                        )
                        cancelled_orders += cancellation["cancelled"]
                        cancellation_failures += cancellation["failed"]
                        paired_cleanup = _cancel_ended_rollout_pending_orders()
                        cancelled_orders += paired_cleanup["cancelled"]
                        cancellation_failures += paired_cleanup["failed"]
                        rolled_back += 1
                        continue
                promotion_result = complete_shadow_rollout(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days, observation=observation,
                    reason=(
                        "灰度绝对门槛及同期 incumbent 零容忍非退化门槛全部通过"
                        if paired_observation["required"]
                        else "首个冠军通过灰度绝对门槛（无 incumbent 基线）"
                    ),
                    expected_candidate_version_id=int(candidate_id),
                )
                session.commit()
                if promotion_result.get("stale"):
                    continue
                cancellation = _cancel_candidate_pending_orders(
                    account_id=account_id, candidate_version_id=candidate_id,
                )
                cancelled_orders += cancellation["cancelled"]
                cancellation_failures += cancellation["failed"]
                promoted += 1
            except Exception as exc:
                session.rollback()
                rollback_result = rollback_champion(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                    reason=f"自动灰度净值核算失败关闭：{type(exc).__name__}",
                    idempotency_key=f"nav-fail-closed:{candidate_id}:{type(exc).__name__}",
                    expected_candidate_version_id=int(candidate_id),
                )
                if (not rollback_result.get("stale")
                        and rollout["champion_version_id"] is not None):
                    _mark_candidate_paired_run_terminal(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        candidate_version_id=int(candidate_id), status="failed",
                    )
                session.commit()
                if rollback_result.get("stale"):
                    continue
                cancellation = _cancel_candidate_pending_orders(
                    account_id=account_id, candidate_version_id=candidate_id,
                )
                cancelled_orders += cancellation["cancelled"]
                cancellation_failures += cancellation["failed"]
                if rollout["champion_version_id"] is not None:
                    paired_cleanup = _cancel_ended_rollout_pending_orders()
                    cancelled_orders += paired_cleanup["cancelled"]
                    cancellation_failures += paired_cleanup["failed"]
                rolled_back += 1
    finally:
        session.close()
    promoted_observation = monitor_promoted_champions()
    rolled_back += promoted_observation["rolled_back"]
    cancelled_orders += promoted_observation["cancelled_orders"]
    cancellation_failures += promoted_observation["cancellation_failures"]
    return {
        "monitored": monitored, "rolled_back": rolled_back, "promoted": promoted,
        "promotion_observations_completed": promoted_observation["completed"],
        "promotion_rolled_back": promoted_observation["rolled_back"],
        "cancelled_orders": cancelled_orders,
        "cancellation_failures": cancellation_failures,
    }

def monitor_promoted_champions() -> dict:
    """Observe promoted champions and restore the previous champion on regression."""
    from ashare.ml.model_lifecycle import complete_champion_observation
    from ashare.ml.model_lifecycle_runtime import load_champion_model
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint

    result = {"completed": 0, "rolled_back": 0,
              "cancelled_orders": 0, "cancellation_failures": 0}
    with SessionLocal() as session:
        rollouts = session.execute(text("""
            SELECT l.owner_id,l.pool_id,l.horizon_days,l.champion_version_id,
                   l.previous_version_id,
                   (SELECT MAX(x.created_at) FROM ml_stock_pool_model_audit x
                    WHERE x.owner_id=l.owner_id AND x.pool_id=l.pool_id
                      AND x.horizon_days=l.horizon_days
                      AND x.action='promoted' AND x.to_version_id=l.champion_version_id
                   ) AS promoted_at,
                   b.account_id,b.market_source,b.adjust_type,a.status AS account_status
            FROM ml_stock_pool_model_lifecycle l
            LEFT JOIN ml_stock_pool_rollout_accounts b
              ON b.owner_id=l.owner_id AND b.pool_id=l.pool_id
             AND b.horizon_days=l.horizon_days
             AND b.candidate_version_id=l.champion_version_id
            LEFT JOIN paper_accounts a ON a.id=b.account_id
            WHERE l.rollout_state='active'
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
              )
            ORDER BY l.owner_id,l.pool_id,l.horizon_days
        """)).mappings().all()

    for rollout in rollouts:
        owner_id = str(rollout["owner_id"])
        pool_id = rollout["pool_id"]
        horizon_days = int(rollout["horizon_days"])
        champion_id = int(rollout["champion_version_id"])
        previous_id = (
            int(rollout["previous_version_id"])
            if rollout["previous_version_id"] is not None else None
        )
        account_id = rollout["account_id"]
        promoted_at = rollout["promoted_at"]
        try:
            # Keep all post-promotion date/time decisions on one request
            # snapshot, including the completed-market-day cutoff.
            observed_at = now_shanghai_naive()
            with SessionLocal() as session:
                locked = session.execute(text("""
                    SELECT rollout_state,champion_version_id,previous_version_id
                    FROM ml_stock_pool_model_lifecycle
                    WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                    FOR UPDATE
                """), {"owner": owner_id, "pool": pool_id,
                       "horizon": horizon_days}).mappings().one_or_none()
                if (locked is None or locked["rollout_state"] != "active"
                        or int(locked["champion_version_id"] or 0) != champion_id
                        or int(locked["previous_version_id"] or 0) != int(previous_id or 0)):
                    session.commit()
                    continue
                # Release the lifecycle row lock before cancel_order acquires
                # the paper-account lock and rechecks lifecycle ownership.
                session.commit()
                if promoted_at is None or promoted_at > observed_at + timedelta(minutes=5):
                    raise ValueError("冠军晋级审计时间缺失或位于未来")
                if not account_id or rollout["account_status"] != "active":
                    raise ValueError("晋级后冠军专用模拟账户不存在或已停用")

                stale_cleanup = _cancel_candidate_pending_orders(
                    account_id=account_id, candidate_version_id=champion_id,
                    created_before=promoted_at,
                )
                result["cancelled_orders"] += stale_cleanup["cancelled"]
                result["cancellation_failures"] += stale_cleanup["failed"]
                start_date = promoted_at.date() + timedelta(days=1)
                now = observed_at
                latest_completed_date = (
                    now.date() if now.hour >= 20 else now.date() - timedelta(days=1)
                )
                if start_date > latest_completed_date:
                    session.commit()
                    continue

                stats_row = session.execute(text("""
                    SELECT
                      (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account
                         AND created_at>=:promoted_at) AS order_count,
                      (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account
                         AND created_at>=:promoted_at AND status='rejected') AS rejected_count,
                      (SELECT COUNT(*) FROM paper_fills WHERE account_id=:account
                         AND trade_date>=:start_date) AS fill_count,
                      (SELECT COUNT(*) FROM paper_fills WHERE account_id=:account
                         AND trade_date>=:start_date
                         AND (commission<0 OR stamp_duty<0 OR transfer_fee<0 OR slippage<0)) AS invalid_fee_count,
                      (SELECT COUNT(*) FROM paper_fills f
                         JOIN paper_orders o ON o.id=f.order_id
                         WHERE o.account_id=:account AND o.created_at<=:promoted_at
                           AND f.trade_date>=:start_date) AS stale_pre_promotion_fill_count,
                      (SELECT COUNT(*) FROM paper_orders
                         WHERE account_id=:account AND created_at<=:promoted_at
                           AND status IN ('pending','partially_filled')) AS stale_pre_promotion_pending_count,
                      (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account
                         AND COALESCE(reason,'') NOT LIKE :tag) AS unattributed_order_count,
                      (SELECT COUNT(*) FROM paper_ledger_entries WHERE account_id=:account
                         AND created_at>=:promoted_at AND event_type IN ('deposit','withdrawal')
                         AND COALESCE(idempotency_key,'')<>CONCAT('account-opening:',:account)) AS cash_movement_count
                """), {"account": account_id, "promoted_at": promoted_at,
                       "start_date": start_date,
                       "tag": f"stock-pool-model:{champion_id};%"}).mappings().one()
                stats = {
                    key: _strict_rollout_count(stats_row[key], key)
                    for key in ("order_count", "rejected_count", "fill_count",
                                "invalid_fee_count", "unattributed_order_count",
                                "cash_movement_count", "stale_pre_promotion_fill_count",
                                "stale_pre_promotion_pending_count")
                }
                try:
                    from ashare.paper_trading.service import reconcile_paper_account
                    reconciliation = reconcile_paper_account(account_id)
                    stats["reconciliation_failed"] = int(
                        reconciliation is None or reconciliation.get("promotion_eligible") is not True
                    )
                except Exception:
                    stats["reconciliation_failed"] = 1
                healthy, reason = assess_rollout_execution(
                    account_status=rollout["account_status"], **stats,
                )
                if not healthy:
                    rollback = rollback_champion(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        reason=f"晋级后冠军观察失败：{reason}",
                        idempotency_key=f"post-promotion-rollback:{champion_id}:{reason}",
                        expected_champion_version_id=champion_id,
                        expected_previous_version_id=previous_id,
                    )
                    if not rollback.get("stale") and previous_id is not None:
                        _mark_candidate_paired_run_terminal(
                            session, owner_id=owner_id, pool_id=pool_id,
                            horizon_days=horizon_days,
                            candidate_version_id=champion_id, status="rolled_back",
                        )
                    session.commit()
                    if rollback.get("stale"):
                        continue
                    cancellation = _cancel_candidate_pending_orders(
                        account_id=account_id, candidate_version_id=champion_id,
                    )
                    result["cancelled_orders"] += cancellation["cancelled"]
                    result["cancellation_failures"] += cancellation["failed"]
                    if previous_id is not None:
                        cleanup_pair = _cancel_ended_rollout_pending_orders()
                        result["cancelled_orders"] += cleanup_pair["cancelled"]
                        result["cancellation_failures"] += cleanup_pair["failed"]
                    result["rolled_back"] += 1
                    continue

                champion_model = load_champion_model(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                )
                expected_fingerprint = stock_pool_pipeline_fingerprint(
                    horizon=horizon_days,
                    minimum_samples=int(champion_model.get("minimum_samples", 1000)),
                    data_source=rollout["market_source"],
                    adjust_type=rollout["adjust_type"],
                )
                if (champion_model.get("pipeline_fingerprint") != expected_fingerprint
                        or champion_model.get("data_source", "baostock") != rollout["market_source"]
                        or champion_model.get("adjust_type", "qfq") != rollout["adjust_type"]):
                    raise ValueError("当前冠军模型与专用模拟账户部署契约不一致")

                trade_dates = session.execute(text("""
                    SELECT DISTINCT trade_date FROM trade_calendar
                    WHERE market='cn' AND is_open=1 AND trade_date>=:start_date
                      AND trade_date<=:latest_completed_date
                    ORDER BY trade_date
                """), {"start_date": start_date,
                       "latest_completed_date": latest_completed_date}).scalars().all()
                if not trade_dates:
                    calendar_coverage = session.execute(text("""
                        SELECT COUNT(*) FROM trade_calendar
                        WHERE market='cn' AND trade_date>=:start_date
                          AND trade_date<=:latest_completed_date
                    """), {"start_date": start_date,
                           "latest_completed_date": latest_completed_date}).scalar_one()
                    if int(calendar_coverage or 0) > 0:
                        # Covered closed-market days are not missing observations.
                        if now - promoted_at > timedelta(days=MAX_PROMOTION_OBSERVATION_DAYS):
                            raise ValueError("晋级后观察期超过 60 天但没有有效交易日")
                        session.commit()
                        continue
                    raise ValueError("晋级后观察期缺少交易日历")
                for trade_date in trade_dates:
                    persist_rollout_nav(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days, candidate_version_id=champion_id,
                        account_id=account_id, trade_date=trade_date,
                        source=rollout["market_source"], adjust_type="none",
                    )
                nav_count = session.execute(text("""
                    SELECT COUNT(*) FROM ml_stock_pool_rollout_nav_snapshots
                    WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                      AND candidate_version_id=:champion AND trade_date>=:start_date
                """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days,
                       "champion": champion_id, "start_date": start_date}).scalar_one()
                if _strict_rollout_count(nav_count, "nav_count") < 20:
                    session.commit()
                    continue
                metrics = load_rollout_nav_metrics(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days, candidate_version_id=champion_id,
                    start_date=start_date,
                )
                if metrics["closed_trades"] < MIN_CLOSED_TRADES:
                    if now - promoted_at <= timedelta(days=MAX_PROMOTION_OBSERVATION_DAYS):
                        session.commit()
                        continue
                    raise ValueError("晋级后观察期超过 60 天但已平仓交易数仍不足")
                paired_observation = None
                if previous_id is not None:
                    paired_observation = _load_promoted_paired_non_regression(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        champion_version_id=champion_id,
                        previous_version_id=previous_id,
                        candidate_account_id=account_id,
                        through_trade_date=trade_dates[-1],
                    )
                    if not paired_observation["ready"]:
                        if now - promoted_at > timedelta(days=MAX_PROMOTION_OBSERVATION_DAYS):
                            raise ValueError("晋级后观察期超过 60 天但同期 paired baseline 仍未就绪")
                        session.commit()
                        continue
                    if paired_observation["relative_gate"].get("passed") is not True:
                        regressions = paired_observation["relative_gate"].get("regressions", [])
                        rollback = rollback_champion(
                            session, owner_id=owner_id, pool_id=pool_id,
                            horizon_days=horizon_days,
                            reason=(
                                "晋级后同期 incumbent 对照退化："
                                + ",".join(regressions or ["paired non-regression gate failed"])
                            ),
                            idempotency_key=(
                                f"post-promotion-paired-rollback:{champion_id}:"
                                f"{paired_observation['comparison_run_id']}:"
                                f"{paired_observation['observation_days']}"
                            ),
                            expected_champion_version_id=champion_id,
                            expected_previous_version_id=previous_id,
                        )
                        if rollback.get("stale"):
                            session.commit()
                            continue
                        _mark_candidate_paired_run_terminal(
                            session, owner_id=owner_id, pool_id=pool_id,
                            horizon_days=horizon_days,
                            candidate_version_id=champion_id, status="rolled_back",
                        )
                        session.commit()
                        cleanup_pair = _cancel_ended_rollout_pending_orders()
                        result["cancelled_orders"] += cleanup_pair["cancelled"]
                        result["cancellation_failures"] += cleanup_pair["failed"]
                        result["rolled_back"] += 1
                        continue
                observation = {
                    **metrics, "data_quality_passed": True,
                    "execution_healthy": True,
                    "source": "verified_paper_ledger_and_daily_bars",
                    "mark_to_market": True,
                    **({
                        "paired_comparison": {
                            "comparison_run_id": paired_observation["comparison_run_id"],
                            "candidate_version_id": champion_id,
                            "incumbent_version_id": previous_id,
                            "through_trade_date": paired_observation["through_trade_date"],
                            "observation_days": paired_observation["observation_days"],
                            "relative_gate": paired_observation["relative_gate"],
                            "candidate_metrics": paired_observation["candidate_metrics"],
                            "incumbent_metrics": paired_observation["incumbent_metrics"],
                        }
                    } if paired_observation is not None else {}),
                }
                if (metrics["net_return"] <= 0
                        or metrics["sharpe_ratio"] < MIN_SHARPE
                        or metrics["max_drawdown"] > MAX_DRAWDOWN):
                    rollback = rollback_champion(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        reason="晋级后观察期净收益、Sharpe 或最大回撤未达标",
                        idempotency_key=f"post-promotion-nav-rollback:{champion_id}:{metrics['observation_days']}",
                        expected_champion_version_id=champion_id,
                        expected_previous_version_id=previous_id,
                    )
                    if not rollback.get("stale") and previous_id is not None:
                        _mark_candidate_paired_run_terminal(
                            session, owner_id=owner_id, pool_id=pool_id,
                            horizon_days=horizon_days,
                            candidate_version_id=champion_id, status="rolled_back",
                        )
                    session.commit()
                    if rollback.get("stale"):
                        continue
                    cancellation = _cancel_candidate_pending_orders(
                        account_id=account_id, candidate_version_id=champion_id,
                    )
                    result["cancelled_orders"] += cancellation["cancelled"]
                    result["cancellation_failures"] += cancellation["failed"]
                    if previous_id is not None:
                        cleanup_pair = _cancel_ended_rollout_pending_orders()
                        result["cancelled_orders"] += cleanup_pair["cancelled"]
                        result["cancellation_failures"] += cleanup_pair["failed"]
                    result["rolled_back"] += 1
                    continue
                completed = complete_champion_observation(
                    session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                    expected_champion_version_id=champion_id,
                    expected_previous_version_id=previous_id,
                    observation=observation,
                )
                if not completed.get("stale") and previous_id is not None:
                    _mark_candidate_paired_run_terminal(
                        session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        candidate_version_id=champion_id, status="completed",
                    )
                session.commit()
                if completed.get("stale"):
                    continue
                cancellation = _cancel_candidate_pending_orders(
                    account_id=account_id, candidate_version_id=champion_id,
                )
                result["cancelled_orders"] += cancellation["cancelled"]
                result["cancellation_failures"] += cancellation["failed"]
                if previous_id is not None:
                    cleanup_pair = _cancel_ended_rollout_pending_orders()
                    result["cancelled_orders"] += cleanup_pair["cancelled"]
                    result["cancellation_failures"] += cleanup_pair["failed"]
                result["completed"] += 1
        except Exception as exc:
            with SessionLocal() as rollback_session:
                rollback = rollback_champion(
                    rollback_session, owner_id=owner_id, pool_id=pool_id,
                    horizon_days=horizon_days,
                    reason=f"晋级后冠军观察失败关闭：{type(exc).__name__}",
                    idempotency_key=f"post-promotion-fail-closed:{champion_id}:{type(exc).__name__}",
                    expected_champion_version_id=champion_id,
                    expected_previous_version_id=previous_id,
                )
                if not rollback.get("stale") and previous_id is not None:
                    _mark_candidate_paired_run_terminal(
                        rollback_session, owner_id=owner_id, pool_id=pool_id,
                        horizon_days=horizon_days,
                        candidate_version_id=champion_id, status="failed",
                    )
                rollback_session.commit()
            if rollback.get("stale"):
                continue
            cancellation = _cancel_candidate_pending_orders(
                account_id=account_id, candidate_version_id=champion_id,
            )
            result["cancelled_orders"] += cancellation["cancelled"]
            result["cancellation_failures"] += cancellation["failed"]
            if previous_id is not None:
                cleanup_pair = _cancel_ended_rollout_pending_orders()
                result["cancelled_orders"] += cleanup_pair["cancelled"]
                result["cancellation_failures"] += cleanup_pair["failed"]
            result["rolled_back"] += 1
    return result


