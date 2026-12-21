"""Atomic provisioning for paired candidate/incumbent paper comparisons.

This module only provisions isolated accounts and immutable comparison metadata.
It does not submit orders or enable the scheduler.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ashare.database import SessionLocal, now_shanghai_naive
from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.model_lifecycle_runtime import _load_version_artifact


_MINIMUM_SAMPLES_MIN = 100
_MINIMUM_SAMPLES_MAX = 2_000_000
_MAX_INITIAL_CASH = Decimal("9999999999999999.9999")
_MONEY_QUANTUM = Decimal("0.0001")
_TRAINING_POLICY = {
    "frequency": "daily",
    "window_calendar_days": 240,
    "as_of_cutoff": "signal_date_inclusive",
    "future_rows": "forbidden",
    "fundamental_source": "baostock_financial",
    "fundamental_announcement_join": "strictly_before_signal_date",
    "fundamental_missing_values": "zero_after_point_in_time_join",
}


def _initial_cash(value) -> Decimal:
    if isinstance(value, bool):
        raise ModelLifecycleError("paired comparison initial_cash 无效")
    try:
        amount = Decimal(str(value)).quantize(_MONEY_QUANTUM)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ModelLifecycleError("paired comparison initial_cash 无效") from exc
    if not amount.is_finite() or amount <= 0 or amount > _MAX_INITIAL_CASH:
        raise ModelLifecycleError("paired comparison initial_cash 超出允许范围")
    return amount


def _validate_identity(owner_id, pool_id, horizon_days, candidate_version_id,
                       incumbent_version_id, common_start_date) -> tuple[str, int, int]:
    try:
        owner = str(uuid.UUID(str(owner_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ModelLifecycleError("paired comparison owner_id 无效") from exc
    if not isinstance(pool_id, str) or not re.fullmatch(r"[a-f0-9]{16}", pool_id):
        raise ModelLifecycleError("paired comparison pool_id 无效")
    if (isinstance(horizon_days, bool) or not isinstance(horizon_days, int)
            or not 1 <= horizon_days <= 60):
        raise ModelLifecycleError("paired comparison horizon_days 无效")
    for value, name in (
        (candidate_version_id, "candidate_version_id"),
        (incumbent_version_id, "incumbent_version_id"),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ModelLifecycleError(f"paired comparison {name} 无效")
    if candidate_version_id == incumbent_version_id:
        raise ModelLifecycleError("candidate 与 incumbent 不能是同一模型版本")
    if not isinstance(common_start_date, date) or isinstance(common_start_date, datetime):
        raise ModelLifecycleError("paired comparison common_start_date 必须是交易日期")
    return owner, candidate_version_id, incumbent_version_id


def _verified_execution_contract(candidate_model: dict, incumbent_model: dict,
                                 *, horizon_days: int) -> tuple[str, str, str]:
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint

    source = candidate_model.get("data_source", "baostock")
    adjust_type = candidate_model.get("adjust_type", "qfq")
    if (not isinstance(source, str) or not source.strip() or source != source.strip()
            or len(source) > 30 or not isinstance(adjust_type, str)
            or adjust_type not in {"qfq", "hfq", "none"}):
        raise ModelLifecycleError("paired comparison 行情源或复权口径无效")
    if (incumbent_model.get("data_source", "baostock") != source
            or incumbent_model.get("adjust_type", "qfq") != adjust_type):
        raise ModelLifecycleError("candidate 与 incumbent 行情源/复权口径不一致")

    minimum_samples = candidate_model.get("minimum_samples", 1000)
    incumbent_minimum_samples = incumbent_model.get("minimum_samples", 1000)
    if (isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int)
            or not _MINIMUM_SAMPLES_MIN <= minimum_samples <= _MINIMUM_SAMPLES_MAX
            or incumbent_minimum_samples != minimum_samples):
        raise ModelLifecycleError("candidate 与 incumbent minimum_samples 不一致或无效")
    expected_fingerprint = stock_pool_pipeline_fingerprint(
        horizon=horizon_days,
        minimum_samples=minimum_samples,
        data_source=source,
        adjust_type=adjust_type,
    )
    if (candidate_model.get("pipeline_fingerprint") != expected_fingerprint
            or incumbent_model.get("pipeline_fingerprint") != expected_fingerprint):
        raise ModelLifecycleError("candidate 与 incumbent Pipeline Fingerprint 不一致")
    if (candidate_model.get("training_policy") != _TRAINING_POLICY
            or incumbent_model.get("training_policy") != _TRAINING_POLICY):
        raise ModelLifecycleError("candidate 与 incumbent 训练窗口策略不一致")

    limit_provider = os.getenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock").strip().lower()
    bar_limit_source = os.getenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock").strip().lower()
    if not limit_provider or not bar_limit_source:
        raise ModelLifecycleError("paired comparison 涨跌停数据源配置无效")
    execution_contract = {
        "contract_version": "stock1-paper-execution-v1",
        "pipeline_fingerprint": expected_fingerprint,
        "market_source": source.strip(),
        "signal_adjust_type": adjust_type,
        "nav_adjust_type": "none",
        "price_limit_provider": limit_provider,
        "price_limit_bar_source": bar_limit_source,
        "order_type": "limit",
        "t_plus_one": True,
        "buy_lot_size": 100,
        "commission_rate": "0.0003",
        "minimum_commission": "5",
        "stamp_duty_rate": "0.0005",
        "transfer_fee_rate": "0.00001",
        "slippage_rate": "0",
    }
    fingerprint = hashlib.sha256(json.dumps(
        execution_contract, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return source.strip(), adjust_type, fingerprint


def _comparison_result(run: dict, bindings: list[dict], *, replay: bool) -> dict:
    by_role = {item["role"]: item for item in bindings}
    if set(by_role) != {"candidate", "incumbent"}:
        raise ModelLifecycleError("paired comparison 双账户绑定不完整，拒绝恢复")
    expected_cash = Decimal(str(run["initial_cash"]))
    for role, item in by_role.items():
        if Decimal(str(item["initial_cash"])) != expected_cash:
            raise ModelLifecycleError(f"paired comparison {role} 账户初始资金与 run 不一致")
    if int(by_role["candidate"]["model_version_id"]) != int(run["candidate_version_id"]):
        raise ModelLifecycleError("paired comparison candidate 账户模型版本不匹配")
    if int(by_role["incumbent"]["model_version_id"]) != int(run["incumbent_version_id"]):
        raise ModelLifecycleError("paired comparison incumbent 账户模型版本不匹配")
    return {
        "comparison_run_id": int(run["id"]),
        "owner_id": str(run["owner_id"]),
        "pool_id": run["pool_id"],
        "horizon_days": int(run["horizon_days"]),
        "candidate_version_id": int(run["candidate_version_id"]),
        "incumbent_version_id": int(run["incumbent_version_id"]),
        "common_start_date": run["common_start_date"].isoformat(),
        "initial_cash": str(expected_cash),
        "execution_fingerprint": run["execution_fingerprint"],
        "market_source": run["market_source"],
        "signal_adjust_type": run["signal_adjust_type"],
        "nav_adjust_type": "none",
        "status": run["status"],
        "accounts": {
            role: {
                "account_id": item["account_id"],
                "model_version_id": int(item["model_version_id"]),
                "initial_cash": str(Decimal(str(item["initial_cash"]))),
            }
            for role, item in by_role.items()
        },
        "idempotent_replay": replay,
    }


def create_paired_comparison_run(
    *,
    owner_id: str,
    pool_id: str,
    horizon_days: int,
    candidate_version_id: int,
    incumbent_version_id: int,
    common_start_date: date,
    initial_cash,
) -> dict:
    """Atomically create a fresh candidate/incumbent account pair for one shadow.

    The function is MySQL-only and internal to the lifecycle scheduler. It
    verifies both immutable artifacts and creates the comparison run, two paper
    accounts, opening ledger rows, owner mappings and role bindings in one
    transaction. It never submits orders.
    """
    owner, candidate_id, incumbent_id = _validate_identity(
        owner_id, pool_id, horizon_days, candidate_version_id,
        incumbent_version_id, common_start_date,
    )
    cash = _initial_cash(initial_cash)
    idempotency_key = hashlib.sha256(
        f"paired-comparison:{owner}:{pool_id}:{horizon_days}:{candidate_id}:{incumbent_id}".encode("utf-8")
    ).hexdigest()
    now = now_shanghai_naive()

    try:
        with SessionLocal() as session, session.begin():
            if session.get_bind().dialect.name != "mysql":
                raise ModelLifecycleError("paired comparison 账户配置仅允许在已迁移的 MySQL 环境中执行")
            lifecycle = session.execute(text("""
                SELECT champion_version_id,candidate_version_id,rollout_state
                FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                FOR UPDATE
            """), {
                "owner": owner, "pool": pool_id, "horizon": horizon_days,
            }).mappings().one_or_none()
            if (lifecycle is None or lifecycle["rollout_state"] != "shadow"
                    or int(lifecycle["candidate_version_id"] or 0) != candidate_id
                    or int(lifecycle["champion_version_id"] or 0) != incumbent_id):
                raise ModelLifecycleError("paired comparison 只允许当前 shadow candidate 与当前 champion 建立")

            candidate_model = _load_version_artifact(
                session, version_id=candidate_id, owner_id=owner, pool_id=pool_id,
                horizon_days=horizon_days, expected_state="candidate",
            )
            incumbent_model = _load_version_artifact(
                session, version_id=incumbent_id, owner_id=owner, pool_id=pool_id,
                horizon_days=horizon_days, expected_state="champion",
            )
            market_source, signal_adjust_type, execution_fingerprint = _verified_execution_contract(
                candidate_model, incumbent_model, horizon_days=horizon_days,
            )

            existing = session.execute(text("""
                SELECT id,owner_id,pool_id,horizon_days,candidate_version_id,
                       incumbent_version_id,common_start_date,initial_cash,
                       execution_fingerprint,market_source,signal_adjust_type,status
                FROM ml_stock_pool_paired_comparison_runs
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                  AND candidate_version_id=:candidate
                FOR UPDATE
            """), {
                "owner": owner, "pool": pool_id, "horizon": horizon_days,
                "candidate": candidate_id,
            }).mappings().one_or_none()
            if existing is not None:
                if (int(existing["incumbent_version_id"]) != incumbent_id
                        or existing["common_start_date"] != common_start_date
                        or Decimal(str(existing["initial_cash"])) != cash
                        or existing["execution_fingerprint"] != execution_fingerprint
                        or existing["market_source"] != market_source
                        or existing["signal_adjust_type"] != signal_adjust_type):
                    raise ModelLifecycleError("paired comparison 已存在但配置不同，拒绝复用")
                bindings = session.execute(text("""
                    SELECT role,model_version_id,account_id,initial_cash
                    FROM ml_stock_pool_paired_comparison_accounts
                    WHERE comparison_run_id=:run
                    ORDER BY role
                    FOR UPDATE
                """), {"run": int(existing["id"])}).mappings().all()
                return _comparison_result(dict(existing), [dict(row) for row in bindings], replay=True)

            run_insert = session.execute(text("""
                INSERT INTO ml_stock_pool_paired_comparison_runs
                  (owner_id,pool_id,horizon_days,candidate_version_id,incumbent_version_id,
                   common_start_date,initial_cash,market_source,signal_adjust_type,
                   nav_adjust_type,execution_fingerprint,idempotency_key,status,
                   created_at,updated_at)
                VALUES
                  (:owner,:pool,:horizon,:candidate,:incumbent,:start_date,:cash,
                   :source,:adjust_type,'none',:fingerprint,:idempotency,'preparing',
                   :created_at,:updated_at)
            """), {
                "owner": owner, "pool": pool_id, "horizon": horizon_days,
                "candidate": candidate_id, "incumbent": incumbent_id,
                "start_date": common_start_date, "cash": cash,
                "source": market_source, "adjust_type": signal_adjust_type,
                "fingerprint": execution_fingerprint, "idempotency": idempotency_key,
                "created_at": now, "updated_at": now,
            })
            run_id = int(run_insert.lastrowid)

            bindings = []
            for role, version_id in (("candidate", candidate_id), ("incumbent", incumbent_id)):
                account_id = str(uuid.uuid4())
                account_name = f"ML comparison {run_id} {role}"
                session.execute(text("""
                    INSERT INTO paper_accounts
                      (id,name,currency,initial_cash,cash_balance,reserved_cash,status,
                       version,created_at,updated_at)
                    VALUES (:id,:name,'CNY',:cash,:cash,0,'active',1,:created,:updated)
                """), {
                    "id": account_id, "name": account_name, "cash": cash,
                    "created": now, "updated": now,
                })
                session.execute(text("""
                    INSERT INTO paper_ledger_entries
                      (id,account_id,idempotency_key,event_type,reference_id,amount,
                       balance_after,created_at)
                    VALUES (:id,:account,:key,'deposit',:reference,:cash,:cash,:created)
                """), {
                    "id": str(uuid.uuid4()), "account": account_id,
                    "key": f"account-opening:{account_id}", "reference": account_id,
                    "cash": cash, "created": now,
                })
                session.execute(text("""
                    INSERT INTO app_user_paper_accounts(user_id,account_id,created_at)
                    VALUES (:owner,:account,:created)
                """), {"owner": owner, "account": account_id, "created": now})
                session.execute(text("""
                    INSERT INTO ml_stock_pool_paired_comparison_accounts
                      (comparison_run_id,owner_id,pool_id,horizon_days,role,
                       model_version_id,account_id,initial_cash,created_at)
                    VALUES (:run,:owner,:pool,:horizon,:role,:version,:account,:cash,:created)
                """), {
                    "run": run_id, "owner": owner, "pool": pool_id,
                    "horizon": horizon_days, "role": role, "version": version_id,
                    "account": account_id, "cash": cash, "created": now,
                })
                bindings.append({
                    "role": role, "model_version_id": version_id,
                    "account_id": account_id, "initial_cash": cash,
                })

            run = {
                "id": run_id, "owner_id": owner, "pool_id": pool_id,
                "horizon_days": horizon_days, "candidate_version_id": candidate_id,
                "incumbent_version_id": incumbent_id,
                "common_start_date": common_start_date, "initial_cash": cash,
                "execution_fingerprint": execution_fingerprint,
                "market_source": market_source, "signal_adjust_type": signal_adjust_type,
                "status": "preparing",
            }
            return _comparison_result(run, bindings, replay=False)
    except IntegrityError as exc:
        raise ModelLifecycleError("paired comparison 并发创建冲突，请重新读取生命周期状态") from exc
