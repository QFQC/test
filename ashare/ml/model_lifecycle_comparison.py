"""Atomic provisioning for paired candidate/incumbent paper comparisons.

This module provisions comparison evidence around the already-bound, fresh
shadow candidate account and creates its fresh incumbent counterpart. It does
not submit orders or enable the scheduler.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from ashare.database import now_shanghai_naive
from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.model_lifecycle_runtime import _load_version_artifact


_MINIMUM_SAMPLES_MIN = 100
_MINIMUM_SAMPLES_MAX = 2_000_000
_TRAINING_POLICY = {
    "frequency": "daily",
    "window_calendar_days": 240,
    "as_of_cutoff": "signal_date_inclusive",
    "future_rows": "forbidden",
    "fundamental_source": "baostock_financial",
    "fundamental_announcement_join": "strictly_before_signal_date",
    "fundamental_missing_values": "zero_after_point_in_time_join",
}


def _validate_identity(owner_id, pool_id, horizon_days, candidate_version_id,
                       candidate_account_id, common_start_date):
    try:
        owner = str(uuid.UUID(str(owner_id)))
        account_id = str(uuid.UUID(str(candidate_account_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ModelLifecycleError("paired comparison owner/account identity 无效") from exc
    if not isinstance(pool_id, str) or not re.fullmatch(r"[a-f0-9]{16}", pool_id):
        raise ModelLifecycleError("paired comparison pool_id 无效")
    if (isinstance(horizon_days, bool) or not isinstance(horizon_days, int)
            or not 1 <= horizon_days <= 60):
        raise ModelLifecycleError("paired comparison horizon_days 无效")
    if (isinstance(candidate_version_id, bool)
            or not isinstance(candidate_version_id, int) or candidate_version_id <= 0):
        raise ModelLifecycleError("paired comparison candidate_version_id 无效")
    if not isinstance(common_start_date, date) or isinstance(common_start_date, datetime):
        raise ModelLifecycleError("paired comparison common_start_date 必须是交易日期")
    return owner, account_id


def _verified_execution_contract(candidate_model: dict, incumbent_model: dict,
                                 *, horizon_days: int) -> tuple[str, str, str]:
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint
    import math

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

    def _universe(model, role):
        value = model.get("stock_pool")
        if not isinstance(value, list) or not value:
            raise ModelLifecycleError(f"paired comparison {role} stock_pool 缺失")
        if any(not isinstance(code, str) or not code.strip() or code != code.strip()
               for code in value):
            raise ModelLifecycleError(f"paired comparison {role} stock_pool 证券代码无效")
        if len(value) != len(set(value)):
            raise ModelLifecycleError(f"paired comparison {role} stock_pool 存在重复证券")
        return sorted(value)

    candidate_universe = _universe(candidate_model, "candidate")
    incumbent_universe = _universe(incumbent_model, "incumbent")
    if candidate_universe != incumbent_universe:
        raise ModelLifecycleError("candidate 与 incumbent 股票池成分不一致")

    def _deployment(model, role):
        value = model.get("deployment_params")
        if not isinstance(value, dict):
            raise ModelLifecycleError(f"paired comparison {role} deployment_params 缺失")
        top_n = value.get("top_n")
        threshold = value.get("min_probability")
        if (isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 100
                or isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                or not math.isfinite(float(threshold)) or not 0 <= float(threshold) <= 1):
            raise ModelLifecycleError(f"paired comparison {role} 部署参数无效")
        try:
            canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ModelLifecycleError(f"paired comparison {role} 部署参数不可规范化") from exc
        return canonical

    candidate_deployment = _deployment(candidate_model, "candidate")
    incumbent_deployment = _deployment(incumbent_model, "incumbent")
    if candidate_deployment != incumbent_deployment:
        raise ModelLifecycleError("candidate 与 incumbent 部署参数不一致")

    limit_provider = os.getenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock").strip().lower()
    bar_limit_source = os.getenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock").strip().lower()
    if not limit_provider or not bar_limit_source:
        raise ModelLifecycleError("paired comparison 涨跌停数据源配置无效")
    universe_sha256 = hashlib.sha256(json.dumps(
        candidate_universe, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")).hexdigest()
    execution_contract = {
        "contract_version": "stock1-paper-execution-v1",
        "pipeline_fingerprint": expected_fingerprint,
        "stock_pool_sha256": universe_sha256,
        "deployment_params": json.loads(candidate_deployment),
        "market_source": source,
        "signal_adjust_type": adjust_type,
        "nav_adjust_type": "none",
        "price_limit_provider": limit_provider,
        "price_limit_bar_source": bar_limit_source,
        "order_type": "limit",
        "t_plus_one": True,
        "buy_lot_size": 100,
        "max_participation_rate": "0.05",
        "max_single_stock_weight": "0.20",
        "commission_rate": "0.0003",
        "minimum_commission": "5",
        "stamp_duty_rate": "0.0005",
        "transfer_fee_rate": "0.00001",
        "slippage_rate": "0.001",
    }
    fingerprint = hashlib.sha256(json.dumps(
        execution_contract, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return source, adjust_type, fingerprint



def _result(run: dict, bindings: list[dict], *, replay: bool) -> dict:
    by_role = {item["role"]: item for item in bindings}
    if set(by_role) != {"candidate", "incumbent"}:
        raise ModelLifecycleError("paired comparison 双账户绑定不完整，拒绝恢复")
    expected_cash = Decimal(str(run["initial_cash"]))
    for role, item in by_role.items():
        if item.get("account_status", "active") != "active":
            raise ModelLifecycleError(f"paired comparison {role} 账户已停用，拒绝恢复")
        if item.get("account_currency", "CNY") != "CNY":
            raise ModelLifecycleError(f"paired comparison {role} 账户币种异常，拒绝恢复")
        if Decimal(str(item.get("account_initial_cash", item["initial_cash"]))) != expected_cash:
            raise ModelLifecycleError(f"paired comparison {role} 账户初始资金与 run 不一致")
        if Decimal(str(item["initial_cash"])) != expected_cash:
            raise ModelLifecycleError(f"paired comparison {role} 绑定初始资金与 run 不一致")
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


def provision_paired_comparison_run(
    session,
    *,
    owner_id: str,
    pool_id: str,
    horizon_days: int,
    candidate_version_id: int,
    candidate_account_id: str,
    common_start_date: date,
) -> dict | None:
    """Bind the fresh shadow account and create a fresh incumbent account atomically.

    Call inside the same MySQL transaction that binds the candidate rollout
    account. Returns None for a first champion (there is no incumbent baseline).
    """
    owner, candidate_account = _validate_identity(
        owner_id, pool_id, horizon_days, candidate_version_id,
        candidate_account_id, common_start_date,
    )
    if session.get_bind().dialect.name != "mysql":
        raise ModelLifecycleError("paired comparison 账户配置仅允许在 MySQL 环境中执行")

    lifecycle = session.execute(text("""
        SELECT champion_version_id,candidate_version_id,rollout_state,rollout_started_at
        FROM ml_stock_pool_model_lifecycle
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
        FOR UPDATE
    """), {
        "owner": owner, "pool": pool_id, "horizon": horizon_days,
    }).mappings().one_or_none()
    if (lifecycle is None or lifecycle["rollout_state"] != "shadow"
            or int(lifecycle["candidate_version_id"] or 0) != candidate_version_id):
        raise ModelLifecycleError("paired comparison 只允许当前 shadow candidate 建立")
    incumbent_id = lifecycle["champion_version_id"]
    if incumbent_id is None:
        return None
    incumbent_id = int(incumbent_id)
    started_at = lifecycle["rollout_started_at"]
    if started_at is None or started_at.date() != common_start_date:
        raise ModelLifecycleError("paired comparison 开始日必须与候选账户灰度起点一致")

    rollout_binding = session.execute(text("""
        SELECT account_id,market_source,adjust_type FROM ml_stock_pool_rollout_accounts
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
          AND candidate_version_id=:candidate
        FOR UPDATE
    """), {
        "owner": owner, "pool": pool_id, "horizon": horizon_days,
        "candidate": candidate_version_id,
    }).mappings().one_or_none()
    if rollout_binding is None or rollout_binding["account_id"] != candidate_account:
        raise ModelLifecycleError("paired comparison candidate account 与灰度账户绑定不一致")

    owned_identity = session.execute(text("""
        SELECT a.status,a.currency,a.initial_cash
        FROM app_user_paper_accounts u
        JOIN paper_accounts a ON a.id=u.account_id
        WHERE u.user_id=:owner AND u.account_id=:account
        FOR UPDATE
    """), {"owner": owner, "account": candidate_account}).mappings().one_or_none()
    if (owned_identity is None or owned_identity["status"] != "active"
            or owned_identity["currency"] != "CNY"):
        raise ModelLifecycleError("paired comparison candidate account 必须属于 owner、处于 active 状态且币种为 CNY")
    initial_cash = Decimal(str(owned_identity["initial_cash"]))
    if initial_cash <= 0:
        raise ModelLifecycleError("paired comparison candidate account 初始资金无效")

    candidate_model = _load_version_artifact(
        session, version_id=candidate_version_id, owner_id=owner, pool_id=pool_id,
        horizon_days=horizon_days, expected_state="candidate",
    )
    incumbent_model = _load_version_artifact(
        session, version_id=incumbent_id, owner_id=owner, pool_id=pool_id,
        horizon_days=horizon_days, expected_state="champion",
    )
    market_source, signal_adjust_type, execution_fingerprint = _verified_execution_contract(
        candidate_model, incumbent_model, horizon_days=horizon_days,
    )
    if (rollout_binding["market_source"] != market_source
            or rollout_binding["adjust_type"] != signal_adjust_type):
        raise ModelLifecycleError("paired comparison 行情配置与候选灰度账户绑定不一致")
    idempotency_key = hashlib.sha256(
        f"paired-comparison:{owner}:{pool_id}:{horizon_days}:{candidate_version_id}:{incumbent_id}".encode("utf-8")
    ).hexdigest()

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
        "candidate": candidate_version_id,
    }).mappings().one_or_none()
    if existing is not None:
        if (int(existing["incumbent_version_id"]) != incumbent_id
                or existing["common_start_date"] != common_start_date
                or Decimal(str(existing["initial_cash"])) != initial_cash
                or existing["execution_fingerprint"] != execution_fingerprint
                or existing["market_source"] != market_source
                or existing["signal_adjust_type"] != signal_adjust_type):
            raise ModelLifecycleError("paired comparison 已存在但配置不同，拒绝复用")
        bindings = session.execute(text("""
            SELECT b.role,b.model_version_id,b.account_id,b.initial_cash,
                   a.status AS account_status,a.currency AS account_currency,
                   a.initial_cash AS account_initial_cash
            FROM ml_stock_pool_paired_comparison_accounts b
            JOIN paper_accounts a ON a.id=b.account_id
            WHERE b.comparison_run_id=:run
            ORDER BY role FOR UPDATE
        """), {"run": int(existing["id"])}).mappings().all()
        result = _result(dict(existing), [dict(row) for row in bindings], replay=True)
        if result["accounts"]["candidate"]["account_id"] != candidate_account:
            raise ModelLifecycleError("paired comparison candidate 账户绑定已变化，拒绝复用")
        return result

    owned = session.execute(text("""
        SELECT a.status,a.last_execution_date,a.cash_balance,a.reserved_cash
        FROM app_user_paper_accounts u
        JOIN paper_accounts a ON a.id=u.account_id
        WHERE u.user_id=:owner AND u.account_id=:account
        FOR UPDATE
    """), {"owner": owner, "account": candidate_account}).mappings().one_or_none()
    if owned is None or owned["status"] != "active" or owned["last_execution_date"] is not None:
        raise ModelLifecycleError("paired comparison candidate account 必须属于 owner 且从未执行")
    if Decimal(str(owned["cash_balance"])) != initial_cash or Decimal(str(owned["reserved_cash"])) != 0:
        raise ModelLifecycleError("paired comparison candidate account 现金状态不干净")
    activity = session.execute(text("""
        SELECT
          (SELECT COUNT(*) FROM paper_orders WHERE account_id=:account) AS orders,
          (SELECT COUNT(*) FROM paper_fills WHERE account_id=:account) AS fills,
          (SELECT COUNT(*) FROM paper_positions WHERE account_id=:account) AS positions,
          (SELECT COUNT(*) FROM paper_ledger_entries
             WHERE account_id=:account
               AND COALESCE(idempotency_key,'')<>CONCAT('account-opening:',:account)) AS other_ledger,
          (SELECT COUNT(*) FROM paper_ledger_entries
             WHERE account_id=:account AND event_type='deposit'
               AND idempotency_key=CONCAT('account-opening:',:account)
               AND amount=:cash AND balance_after=:cash) AS opening_count
    """), {"account": candidate_account, "cash": initial_cash}).mappings().one()
    if (int(activity["orders"] or 0) or int(activity["fills"] or 0)
            or int(activity["positions"] or 0) or int(activity["other_ledger"] or 0)
            or int(activity["opening_count"] or 0) != 1):
        raise ModelLifecycleError("paired comparison candidate account 必须是无历史交易且账本干净的开户账户")

    now = now_shanghai_naive()
    run_insert = session.execute(text("""
        INSERT INTO ml_stock_pool_paired_comparison_runs
          (owner_id,pool_id,horizon_days,candidate_version_id,incumbent_version_id,
           common_start_date,initial_cash,market_source,signal_adjust_type,
           nav_adjust_type,execution_fingerprint,idempotency_key,status,created_at,updated_at)
        VALUES
          (:owner,:pool,:horizon,:candidate,:incumbent,:start_date,:cash,
           :source,:adjust_type,'none',:fingerprint,:idempotency,'preparing',:created,:updated)
    """), {
        "owner": owner, "pool": pool_id, "horizon": horizon_days,
        "candidate": candidate_version_id, "incumbent": incumbent_id,
        "start_date": common_start_date, "cash": initial_cash,
        "source": market_source, "adjust_type": signal_adjust_type,
        "fingerprint": execution_fingerprint, "idempotency": idempotency_key,
        "created": now, "updated": now,
    })
    run_id = int(run_insert.lastrowid)

    # Reuse the candidate's just-created rollout account; only the incumbent
    # baseline account is created here, with matching opening cash and owner.
    baseline_account_id = str(uuid.uuid4())
    session.execute(text("""
        INSERT INTO paper_accounts
          (id,name,currency,initial_cash,cash_balance,reserved_cash,status,version,created_at,updated_at)
        VALUES (:id,:name,'CNY',:cash,:cash,0,'active',1,:created,:updated)
    """), {
        "id": baseline_account_id, "name": f"ML comparison {run_id} incumbent",
        "cash": initial_cash, "created": now, "updated": now,
    })
    session.execute(text("""
        INSERT INTO paper_ledger_entries
          (id,account_id,idempotency_key,event_type,reference_id,amount,balance_after,created_at)
        VALUES (:id,:account,:key,'deposit',:reference,:cash,:cash,:created)
    """), {
        "id": str(uuid.uuid4()), "account": baseline_account_id,
        "key": f"account-opening:{baseline_account_id}", "reference": baseline_account_id,
        "cash": initial_cash, "created": now,
    })
    session.execute(text("""
        INSERT INTO app_user_paper_accounts(user_id,account_id,created_at)
        VALUES (:owner,:account,:created)
    """), {"owner": owner, "account": baseline_account_id, "created": now})

    for role, version_id, account_id in (
        ("candidate", candidate_version_id, candidate_account),
        ("incumbent", incumbent_id, baseline_account_id),
    ):
        session.execute(text("""
            INSERT INTO ml_stock_pool_paired_comparison_accounts
              (comparison_run_id,owner_id,pool_id,horizon_days,role,
               model_version_id,account_id,initial_cash,created_at)
            VALUES (:run,:owner,:pool,:horizon,:role,:version,:account,:cash,:created)
        """), {
            "run": run_id, "owner": owner, "pool": pool_id,
            "horizon": horizon_days, "role": role, "version": version_id,
            "account": account_id, "cash": initial_cash, "created": now,
        })
    run = {
        "id": run_id, "owner_id": owner, "pool_id": pool_id,
        "horizon_days": horizon_days, "candidate_version_id": candidate_version_id,
        "incumbent_version_id": incumbent_id, "common_start_date": common_start_date,
        "initial_cash": initial_cash, "execution_fingerprint": execution_fingerprint,
        "market_source": market_source, "signal_adjust_type": signal_adjust_type,
        "status": "preparing",
    }
    bindings = [
        {"role": "candidate", "model_version_id": candidate_version_id,
         "account_id": candidate_account, "initial_cash": initial_cash,
         "account_status": "active", "account_currency": "CNY",
         "account_initial_cash": initial_cash},
        {"role": "incumbent", "model_version_id": incumbent_id,
         "account_id": baseline_account_id, "initial_cash": initial_cash,
         "account_status": "active", "account_initial_cash": initial_cash},
    ]
    return _result(run, bindings, replay=False)


def assess_paired_non_regression(
    *,
    candidate_metrics,
    incumbent_metrics,
    candidate_trade_dates,
    incumbent_trade_dates,
    initial_cash,
    candidate_initial_cash,
    incumbent_initial_cash,
    expected_execution_fingerprint,
    candidate_execution_fingerprint,
    incumbent_execution_fingerprint,
    common_start_date,
    minimum_observations: int,
) -> dict:
    """Apply the zero-tolerance candidate-vs-incumbent paired evidence gate.

    Metrics must already be calculated from the exact same paired NAV date
    sequence. This function validates that evidence contract and compares only
    net return, Sharpe ratio and maximum drawdown; it does not invent a
    performance tolerance or replace the absolute promotion gates.
    """
    from collections.abc import Mapping, Sequence
    import math
    from datetime import date, datetime
    from decimal import Decimal, InvalidOperation

    def _cash(value, name):
        if isinstance(value, bool):
            raise ModelLifecycleError(f"paired comparison {name} 无效")
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ModelLifecycleError(f"paired comparison {name} 无效") from exc
        if not amount.is_finite() or amount <= 0:
            raise ModelLifecycleError(f"paired comparison {name} 必须为正数")
        return amount

    if (isinstance(minimum_observations, bool)
            or not isinstance(minimum_observations, int)
            or minimum_observations < 2):
        raise ModelLifecycleError("paired comparison minimum_observations 不得少于 2")
    cash_values = (
        _cash(initial_cash, "initial_cash"),
        _cash(candidate_initial_cash, "candidate_initial_cash"),
        _cash(incumbent_initial_cash, "incumbent_initial_cash"),
    )
    if len(set(cash_values)) != 1:
        raise ModelLifecycleError("candidate/incumbent 初始资金不一致，拒绝配对比较")

    fingerprints = (
        expected_execution_fingerprint,
        candidate_execution_fingerprint,
        incumbent_execution_fingerprint,
    )
    if any(
        not isinstance(value, str) or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
        for value in fingerprints
    ) or len(set(fingerprints)) != 1:
        raise ModelLifecycleError("candidate/incumbent execution fingerprint 不一致或无效")

    def _dates(values, name):
        if (not isinstance(values, Sequence) or isinstance(values, (str, bytes))
                or not values):
            raise ModelLifecycleError(f"paired comparison {name} 日期序列缺失")
        parsed = []
        for value in values:
            if isinstance(value, datetime) or not isinstance(value, date):
                raise ModelLifecycleError(f"paired comparison {name} 含无效交易日期")
            parsed.append(value)
        if parsed != sorted(parsed) or len(set(parsed)) != len(parsed):
            raise ModelLifecycleError(f"paired comparison {name} 日期必须严格递增且唯一")
        return parsed

    candidate_dates = _dates(candidate_trade_dates, "candidate")
    incumbent_dates = _dates(incumbent_trade_dates, "incumbent")
    if candidate_dates != incumbent_dates:
        raise ModelLifecycleError("candidate/incumbent NAV 交易日期不完全配对")
    if (not isinstance(common_start_date, date) or isinstance(common_start_date, datetime)
            or candidate_dates[0] < common_start_date):
        raise ModelLifecycleError("paired comparison 交易日期早于共同开始日或开始日无效")
    if len(candidate_dates) < minimum_observations:
        raise ModelLifecycleError("paired comparison 共同交易日样本不足")

    def _metric(metrics, key):
        if not isinstance(metrics, Mapping):
            raise ModelLifecycleError("paired comparison 指标缺失")
        value = metrics.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ModelLifecycleError(f"paired comparison 指标 {key} 缺失或非有限数值")
        result = float(value)
        if key == "net_return" and result <= -1.0:
            raise ModelLifecycleError("paired comparison net_return 无效")
        if key == "max_drawdown" and not 0 <= result <= 1:
            raise ModelLifecycleError("paired comparison max_drawdown 无效")
        return result

    candidate = {
        key: _metric(candidate_metrics, key)
        for key in ("net_return", "sharpe_ratio", "max_drawdown")
    }
    incumbent = {
        key: _metric(incumbent_metrics, key)
        for key in ("net_return", "sharpe_ratio", "max_drawdown")
    }
    checks = {
        "net_return": candidate["net_return"] >= incumbent["net_return"],
        "sharpe_ratio": candidate["sharpe_ratio"] >= incumbent["sharpe_ratio"],
        "max_drawdown": candidate["max_drawdown"] <= incumbent["max_drawdown"],
    }
    regressions = [name for name, passed in checks.items() if not passed]
    return {
        "passed": not regressions,
        "status": "passed" if not regressions else "regressed",
        "regressions": regressions,
        "observation_days": len(candidate_dates),
        "common_start_date": common_start_date.isoformat(),
        "first_trade_date": candidate_dates[0].isoformat(),
        "last_trade_date": candidate_dates[-1].isoformat(),
        "initial_cash": str(cash_values[0]),
        "execution_fingerprint": expected_execution_fingerprint,
        "candidate_metrics": candidate,
        "incumbent_metrics": incumbent,
        "checks": checks,
        "comparison_policy": "zero_tolerance_non_regression",
    }


def _normalize_paired_nav_evidence(
    evidence,
    *,
    role: str,
    expected_account_id: str,
    trade_date: date,
    expected_initial_cash: Decimal,
    expected_execution_fingerprint: str,
) -> dict:
    from collections.abc import Mapping
    from decimal import Decimal, InvalidOperation

    if not isinstance(evidence, Mapping):
        raise ModelLifecycleError(f"paired comparison {role} NAV evidence 缺失")
    if evidence.get("account_id") != expected_account_id:
        raise ModelLifecycleError(f"paired comparison {role} NAV account 归属不匹配")
    if evidence.get("trade_date") != trade_date:
        raise ModelLifecycleError(f"paired comparison {role} NAV 日期不匹配")
    if (evidence.get("data_quality_passed") is not True
            or evidence.get("ledger_reconciled") is not True
            or evidence.get("execution_complete") is not True):
        raise ModelLifecycleError(f"paired comparison {role} 行情质量、账本对账或执行完整性未通过")
    for counter in ("external_cash_flow_count", "unattributed_order_count", "invalid_fee_count"):
        value = evidence.get(counter)
        if isinstance(value, bool) or not isinstance(value, int) or value != 0:
            raise ModelLifecycleError(f"paired comparison {role} {counter} 非零或缺失")
    if evidence.get("execution_fingerprint") != expected_execution_fingerprint:
        raise ModelLifecycleError(f"paired comparison {role} execution fingerprint 不匹配")
    if (not isinstance(expected_execution_fingerprint, str)
            or len(expected_execution_fingerprint) != 64
            or any(ch not in "0123456789abcdef" for ch in expected_execution_fingerprint)):
        raise ModelLifecycleError("paired comparison execution fingerprint 无效")

    def _decimal(name, *, allow_zero):
        value = evidence.get(name)
        if isinstance(value, bool):
            raise ModelLifecycleError(f"paired comparison {role} {name} 无效")
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ModelLifecycleError(f"paired comparison {role} {name} 无效") from exc
        if not amount.is_finite() or amount < 0 or (not allow_zero and amount <= 0):
            raise ModelLifecycleError(f"paired comparison {role} {name} 数值范围无效")
        return amount

    initial_cash = _decimal("initial_cash", allow_zero=False)
    cash = _decimal("cash", allow_zero=True)
    market_value = _decimal("market_value", allow_zero=True)
    nav = _decimal("nav", allow_zero=False)
    if initial_cash != expected_initial_cash:
        raise ModelLifecycleError(f"paired comparison {role} initial_cash 与 run 不一致")
    if cash + market_value != nav:
        raise ModelLifecycleError(f"paired comparison {role} NAV 不等于现金与持仓市值之和")

    def _sha256(name):
        value = evidence.get(name)
        if (not isinstance(value, str) or len(value) != 64
                or any(ch not in "0123456789abcdef" for ch in value)):
            raise ModelLifecycleError(f"paired comparison {role} {name} 无效")
        return value

    return {
        "account_id": expected_account_id,
        "trade_date": trade_date,
        "initial_cash": initial_cash,
        "cash": cash,
        "market_value": market_value,
        "nav": nav,
        "input_sha256": _sha256("input_sha256"),
        "market_input_sha256": _sha256("market_input_sha256"),
        "ledger_sha256": _sha256("ledger_sha256"),
    }


def record_paired_nav(
    session,
    *,
    comparison_run_id: int,
    trade_date: date,
    candidate_evidence,
    incumbent_evidence,
) -> dict:
    """Persist one same-day pair only after both account evidence sets pass."""
    if (isinstance(comparison_run_id, bool) or not isinstance(comparison_run_id, int)
            or comparison_run_id <= 0):
        raise ModelLifecycleError("paired comparison run id 无效")
    if not isinstance(trade_date, date) or isinstance(trade_date, datetime):
        raise ModelLifecycleError("paired comparison trade_date 必须是纯 date")
    if session.get_bind().dialect.name != "mysql":
        raise ModelLifecycleError("paired NAV 证据仅允许写入 MySQL")
    run = session.execute(text("""
        SELECT id,owner_id,pool_id,horizon_days,candidate_version_id,
               incumbent_version_id,common_start_date,initial_cash,
               execution_fingerprint,status
        FROM ml_stock_pool_paired_comparison_runs
        WHERE id=:run
        FOR UPDATE
    """), {"run": comparison_run_id}).mappings().one_or_none()
    if run is None or trade_date < run["common_start_date"]:
        raise ModelLifecycleError("paired comparison run 不存在或交易日期早于共同开始日")

    binding_rows = session.execute(text("""
        SELECT b.role,b.model_version_id,b.account_id,b.initial_cash,
               a.status AS account_status,a.currency AS account_currency,
               a.initial_cash AS account_initial_cash
        FROM ml_stock_pool_paired_comparison_accounts b
        JOIN paper_accounts a ON a.id=b.account_id
        WHERE b.comparison_run_id=:run
        ORDER BY b.role
        FOR UPDATE
    """), {"run": comparison_run_id}).mappings().all()
    bindings = {row["role"]: dict(row) for row in binding_rows}
    if set(bindings) != {"candidate", "incumbent"}:
        raise ModelLifecycleError("paired comparison 双账户绑定不完整")
    if (int(bindings["candidate"]["model_version_id"]) != int(run["candidate_version_id"])
            or int(bindings["incumbent"]["model_version_id"]) != int(run["incumbent_version_id"])):
        raise ModelLifecycleError("paired comparison 账户 role 与模型版本不匹配")
    if bindings["candidate"]["account_id"] == bindings["incumbent"]["account_id"]:
        raise ModelLifecycleError("candidate 与 incumbent 不能共用模拟账户")
    run_cash = Decimal(str(run["initial_cash"]))
    for role, binding in bindings.items():
        if (binding["account_status"] != "active" or binding["account_currency"] != "CNY"
                or Decimal(str(binding["initial_cash"])) != run_cash
                or Decimal(str(binding["account_initial_cash"])) != run_cash):
            raise ModelLifecycleError(f"paired comparison {role} 账户状态或初始资金异常")

    candidate = _normalize_paired_nav_evidence(
        candidate_evidence,
        role="candidate",
        expected_account_id=bindings["candidate"]["account_id"],
        trade_date=trade_date,
        expected_initial_cash=run_cash,
        expected_execution_fingerprint=run["execution_fingerprint"],
    )
    incumbent = _normalize_paired_nav_evidence(
        incumbent_evidence,
        role="incumbent",
        expected_account_id=bindings["incumbent"]["account_id"],
        trade_date=trade_date,
        expected_initial_cash=run_cash,
        expected_execution_fingerprint=run["execution_fingerprint"],
    )
    if candidate["account_id"] == incumbent["account_id"]:
        raise ModelLifecycleError("candidate 与 incumbent 不能共用模拟账户")
    if candidate["market_input_sha256"] != incumbent["market_input_sha256"]:
        raise ModelLifecycleError("candidate/incumbent 共同市场输入指纹不一致")

    existing = session.execute(text("""
        SELECT candidate_account_id,incumbent_account_id,
               candidate_cash,candidate_market_value,candidate_nav,
               incumbent_cash,incumbent_market_value,incumbent_nav,
               execution_fingerprint,candidate_input_sha256,incumbent_input_sha256,
               market_input_sha256,candidate_ledger_sha256,incumbent_ledger_sha256
        FROM ml_stock_pool_paired_comparison_nav
        WHERE comparison_run_id=:run AND trade_date=:trade_date
        FOR UPDATE
    """), {"run": comparison_run_id, "trade_date": trade_date}).mappings().one_or_none()
    values = {
        "candidate_account_id": candidate["account_id"],
        "incumbent_account_id": incumbent["account_id"],
        "candidate_cash": candidate["cash"],
        "candidate_market_value": candidate["market_value"],
        "candidate_nav": candidate["nav"],
        "incumbent_cash": incumbent["cash"],
        "incumbent_market_value": incumbent["market_value"],
        "incumbent_nav": incumbent["nav"],
        "execution_fingerprint": run["execution_fingerprint"],
        "candidate_input_sha256": candidate["input_sha256"],
        "incumbent_input_sha256": incumbent["input_sha256"],
        "market_input_sha256": candidate["market_input_sha256"],
        "candidate_ledger_sha256": candidate["ledger_sha256"],
        "incumbent_ledger_sha256": incumbent["ledger_sha256"],
    }
    if existing is not None:
        if any(existing[key] != value for key, value in values.items()):
            raise ModelLifecycleError("paired NAV 同日证据已存在但内容不同，拒绝覆盖")
        return {
            "comparison_run_id": comparison_run_id,
            "trade_date": trade_date.isoformat(),
            "status": run["status"],
            "idempotent_replay": True,
        }
    if run["status"] not in {"preparing", "running"}:
        raise ModelLifecycleError("paired comparison run 已结束，拒绝新增 NAV")
    now = now_shanghai_naive()
    session.execute(text("""
        INSERT INTO ml_stock_pool_paired_comparison_nav
          (comparison_run_id,trade_date,candidate_role,candidate_account_id,
           incumbent_role,incumbent_account_id,candidate_cash,candidate_market_value,
           candidate_nav,incumbent_cash,incumbent_market_value,incumbent_nav,
           execution_fingerprint,candidate_input_sha256,incumbent_input_sha256,
           market_input_sha256,candidate_ledger_sha256,incumbent_ledger_sha256,created_at)
        VALUES
          (:run,:trade_date,'candidate',:candidate_account,'incumbent',:incumbent_account,
           :candidate_cash,:candidate_market_value,:candidate_nav,
           :incumbent_cash,:incumbent_market_value,:incumbent_nav,
           :fingerprint,:candidate_input,:incumbent_input,:market_input,
           :candidate_ledger,:incumbent_ledger,:created_at)
    """), {
        "run": comparison_run_id, "trade_date": trade_date,
        "candidate_account": candidate["account_id"],
        "incumbent_account": incumbent["account_id"],
        "candidate_cash": candidate["cash"],
        "candidate_market_value": candidate["market_value"],
        "candidate_nav": candidate["nav"],
        "incumbent_cash": incumbent["cash"],
        "incumbent_market_value": incumbent["market_value"],
        "incumbent_nav": incumbent["nav"],
        "fingerprint": run["execution_fingerprint"],
        "candidate_input": candidate["input_sha256"],
        "incumbent_input": incumbent["input_sha256"],
        "market_input": candidate["market_input_sha256"],
        "candidate_ledger": candidate["ledger_sha256"],
        "incumbent_ledger": incumbent["ledger_sha256"],
        "created_at": now,
    })
    session.execute(text("""
        UPDATE ml_stock_pool_paired_comparison_runs
        SET status='running',updated_at=:updated_at
        WHERE id=:run AND status='preparing'
    """), {"run": comparison_run_id, "updated_at": now})
    return {
        "comparison_run_id": comparison_run_id,
        "trade_date": trade_date.isoformat(),
        "status": "running",
        "idempotent_replay": False,
    }


def _calculate_paired_nav_metrics(rows, *, initial_cash: Decimal,
                                  minimum_observations: int = 20) -> dict:
    """Calculate each side's metrics from one exact paired NAV date sequence.

    The common initial cash is the starting NAV, so the first observed day's
    return and drawdown are not silently discarded.
    """
    import math
    from datetime import date, datetime
    from decimal import Decimal, InvalidOperation

    if (isinstance(minimum_observations, bool)
            or not isinstance(minimum_observations, int)
            or minimum_observations < 20):
        raise ModelLifecycleError("paired NAV 至少需要 20 个完整交易日")
    try:
        starting_nav = Decimal(str(initial_cash))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ModelLifecycleError("paired NAV 初始资金无效") from exc
    if not starting_nav.is_finite() or starting_nav <= 0:
        raise ModelLifecycleError("paired NAV 初始资金必须为正数")
    if not isinstance(rows, (list, tuple)) or len(rows) < minimum_observations:
        raise ModelLifecycleError("paired NAV 共同交易日样本不足")

    dates = []
    values = []
    for row in rows:
        if not isinstance(row, dict) and not hasattr(row, "get"):
            raise ModelLifecycleError("paired NAV 记录格式无效")
        trade_day = row.get("trade_date")
        if isinstance(trade_day, datetime) or not isinstance(trade_day, date):
            raise ModelLifecycleError("paired NAV 交易日期无效")
        dates.append(trade_day)
        try:
            value = Decimal(str(row.get("nav")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ModelLifecycleError("paired NAV 数值无效") from exc
        if not value.is_finite() or value <= 0:
            raise ModelLifecycleError("paired NAV 必须为正数且有限")
        values.append(value)

    if dates != sorted(dates) or len(dates) != len(set(dates)):
        raise ModelLifecycleError("paired NAV 日期必须严格递增且唯一")
    decimal_values = [starting_nav, *values]
    returns = [
        float(decimal_values[index] / decimal_values[index - 1] - Decimal("1"))
        for index in range(1, len(decimal_values))
    ]
    if any(not math.isfinite(value) for value in returns):
        raise ModelLifecycleError("paired NAV 日收益包含非有限值")
    mean_return = sum(returns) / len(returns)
    variance = sum((value - mean_return) ** 2 for value in returns) / max(1, len(returns) - 1)
    deviation = math.sqrt(variance)
    sharpe = mean_return / deviation * math.sqrt(252) if deviation > 0 else 0.0
    peak = starting_nav
    max_drawdown = 0.0
    for value in values:
        peak = max(peak, value)
        max_drawdown = max(max_drawdown, float((peak - value) / peak))
    result = {
        "net_return": float(values[-1] / starting_nav - Decimal("1")),
        "sharpe_ratio": sharpe,
        "max_drawdown": max_drawdown,
        "observation_days": len(values),
        "first_trade_date": dates[0].isoformat(),
        "last_trade_date": dates[-1].isoformat(),
    }
    if any(not math.isfinite(value) for value in result.values() if isinstance(value, float)):
        raise ModelLifecycleError("paired NAV 指标包含非有限值")
    return result


def load_paired_comparison_metrics(
    session,
    *,
    comparison_run_id: int,
    through_trade_date: date,
    minimum_observations: int = 20,
) -> dict:
    """Load complete, paired MySQL evidence through an explicit market date."""
    if session.get_bind().dialect.name != "mysql":
        raise ModelLifecycleError("paired comparison metrics 仅允许从 MySQL 读取")
    if (isinstance(comparison_run_id, bool) or not isinstance(comparison_run_id, int)
            or comparison_run_id <= 0):
        raise ModelLifecycleError("paired comparison run id 无效")
    if not isinstance(through_trade_date, date) or isinstance(through_trade_date, datetime):
        raise ModelLifecycleError("paired comparison through_trade_date 必须是纯 date")
    run = session.execute(text("""
        SELECT id,owner_id,pool_id,horizon_days,candidate_version_id,
               incumbent_version_id,common_start_date,initial_cash,
               execution_fingerprint,status
        FROM ml_stock_pool_paired_comparison_runs
        WHERE id=:run
    """), {"run": comparison_run_id}).mappings().one_or_none()
    if run is None or run["status"] not in {"running", "completed"}:
        raise ModelLifecycleError("paired comparison run 不存在或尚未开始")
    if through_trade_date < run["common_start_date"]:
        raise ModelLifecycleError("paired comparison 统计截止日早于共同开始日")

    bindings = session.execute(text("""
        SELECT b.role,b.model_version_id,b.account_id,b.initial_cash,
               a.status AS account_status,a.currency AS account_currency,
               a.initial_cash AS account_initial_cash
        FROM ml_stock_pool_paired_comparison_accounts b
        JOIN paper_accounts a ON a.id=b.account_id
        WHERE b.comparison_run_id=:run
        ORDER BY b.role
    """), {"run": comparison_run_id}).mappings().all()
    by_role = {row["role"]: row for row in bindings}
    if set(by_role) != {"candidate", "incumbent"}:
        raise ModelLifecycleError("paired comparison 双账户绑定不完整")
    if (int(by_role["candidate"]["model_version_id"]) != int(run["candidate_version_id"])
            or int(by_role["incumbent"]["model_version_id"]) != int(run["incumbent_version_id"])
            or by_role["candidate"]["account_id"] == by_role["incumbent"]["account_id"]):
        raise ModelLifecycleError("paired comparison 账户 role/model version 绑定异常")
    starting_cash = Decimal(str(run["initial_cash"]))
    for role, binding in by_role.items():
        if (binding["account_status"] != "active" or binding["account_currency"] != "CNY"
                or Decimal(str(binding["initial_cash"])) != starting_cash
                or Decimal(str(binding["account_initial_cash"])) != starting_cash):
            raise ModelLifecycleError(f"paired comparison {role} 账户状态或初始资金异常")

    nav_rows = session.execute(text("""
        SELECT trade_date,candidate_account_id,incumbent_account_id,
               candidate_nav,incumbent_nav,execution_fingerprint,
               candidate_input_sha256,incumbent_input_sha256,market_input_sha256
        FROM ml_stock_pool_paired_comparison_nav
        WHERE comparison_run_id=:run AND trade_date>=:start_date
          AND trade_date<=:through_date
        ORDER BY trade_date
    """), {
        "run": comparison_run_id,
        "start_date": run["common_start_date"],
        "through_date": through_trade_date,
    }).mappings().all()
    if not nav_rows:
        raise ModelLifecycleError("paired comparison 尚无共同 NAV 证据")

    expected_dates = session.execute(text("""
        SELECT trade_date FROM trade_calendar
        WHERE market='cn' AND is_open=1
          AND trade_date>=:start_date AND trade_date<=:through_date
        ORDER BY trade_date
    """), {
        "start_date": run["common_start_date"],
        "through_date": through_trade_date,
    }).scalars().all()
    actual_dates = [row["trade_date"] for row in nav_rows]
    if actual_dates != expected_dates:
        raise ModelLifecycleError("paired comparison 存在缺失交易日或非配对 NAV，拒绝计算指标")

    candidate_rows = []
    incumbent_rows = []
    for row in nav_rows:
        if (row["candidate_account_id"] != by_role["candidate"]["account_id"]
                or row["incumbent_account_id"] != by_role["incumbent"]["account_id"]
                or row["execution_fingerprint"] != run["execution_fingerprint"]
                or not row["market_input_sha256"]
                or len(row["market_input_sha256"]) != 64
                or len(row["candidate_input_sha256"]) != 64
                or len(row["incumbent_input_sha256"]) != 64):
            raise ModelLifecycleError("paired comparison NAV 账户、执行指纹或行情输入证据不一致")
        candidate_rows.append({"trade_date": row["trade_date"], "nav": row["candidate_nav"]})
        incumbent_rows.append({"trade_date": row["trade_date"], "nav": row["incumbent_nav"]})

    candidate_metrics = _calculate_paired_nav_metrics(
        candidate_rows, initial_cash=starting_cash,
        minimum_observations=minimum_observations,
    )
    incumbent_metrics = _calculate_paired_nav_metrics(
        incumbent_rows, initial_cash=starting_cash,
        minimum_observations=minimum_observations,
    )
    candidate_dates = [row["trade_date"] for row in candidate_rows]
    incumbent_dates = [row["trade_date"] for row in incumbent_rows]
    gate = assess_paired_non_regression(
        candidate_metrics=candidate_metrics,
        incumbent_metrics=incumbent_metrics,
        candidate_trade_dates=candidate_dates,
        incumbent_trade_dates=incumbent_dates,
        initial_cash=starting_cash,
        candidate_initial_cash=by_role["candidate"]["initial_cash"],
        incumbent_initial_cash=by_role["incumbent"]["initial_cash"],
        expected_execution_fingerprint=run["execution_fingerprint"],
        candidate_execution_fingerprint=run["execution_fingerprint"],
        incumbent_execution_fingerprint=run["execution_fingerprint"],
        common_start_date=run["common_start_date"],
        minimum_observations=minimum_observations,
    )
    return {
        "comparison_run_id": comparison_run_id,
        "status": run["status"],
        "through_trade_date": through_trade_date.isoformat(),
        "candidate_metrics": candidate_metrics,
        "incumbent_metrics": incumbent_metrics,
        "relative_gate": gate,
    }


def paired_order_plan_sha256(plan) -> str:
    """Canonical digest for one role's complete next-session order plan."""
    if not isinstance(plan, list):
        raise ModelLifecycleError("paired order plan 必须是列表")
    normalized = []
    for item in plan:
        if not isinstance(item, dict):
            raise ModelLifecycleError("paired order plan 项无效")
        code, side = item.get("code"), item.get("side")
        quantity, price = item.get("quantity"), item.get("limit_price")
        if (not isinstance(code, str) or not code or code != code.strip()
                or side not in {"buy", "sell"}
                or isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0):
            raise ModelLifecycleError("paired order plan 身份或数量无效")
        try:
            amount = Decimal(str(price))
        except Exception as exc:
            raise ModelLifecycleError("paired order plan 限价无效") from exc
        if not amount.is_finite() or amount <= 0:
            raise ModelLifecycleError("paired order plan 限价无效")
        normalized.append({
            "code": code,
            "side": side,
            "quantity": quantity,
            "limit_price": format(amount.quantize(Decimal("0.0001")), "f"),
        })
    normalized.sort(key=lambda row: (row["code"], row["side"], row["quantity"], row["limit_price"]))
    return hashlib.sha256(json.dumps(
        normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")).hexdigest()


def begin_paired_order_batch(session, *, comparison_run_id: int, trade_date: date) -> str:
    if (isinstance(comparison_run_id, bool) or not isinstance(comparison_run_id, int)
            or comparison_run_id <= 0 or not isinstance(trade_date, date)
            or isinstance(trade_date, datetime)):
        raise ModelLifecycleError("paired order batch run/date 无效")
    run = session.execute(text("""
        SELECT status,order_batch_trade_date,order_batch_status
        FROM ml_stock_pool_paired_comparison_runs
        WHERE id=:run FOR UPDATE
    """), {"run": comparison_run_id}).mappings().one_or_none()
    if run is None or run["status"] not in {"preparing", "running"}:
        raise ModelLifecycleError("paired comparison run 不存在或已结束")
    batch_status = run["order_batch_status"] or "none"
    if batch_status == "staged":
        if run["order_batch_trade_date"] != trade_date:
            raise ModelLifecycleError("上一 paired order batch 尚未执行完成")
        return "staged"
    if batch_status == "preparing":
        if run["order_batch_trade_date"] != trade_date:
            raise ModelLifecycleError("未完成的 paired order batch 必须先恢复")
        return "preparing"
    if (batch_status in {"failed", "executed"}
            and run["order_batch_trade_date"] is not None
            and trade_date <= run["order_batch_trade_date"]):
        # A partially staged batch may have left terminal rows under the same
        # idempotency keys. Reusing them, or moving the batch date backwards,
        # could falsely stage an empty side or replay stale orders.
        raise ModelLifecycleError("paired order batch 日期必须晚于上次失败或已执行批次")
    if batch_status not in {"none", "failed", "executed"}:
        raise ModelLifecycleError("paired order batch 状态无效")
    session.execute(text("""
        UPDATE ml_stock_pool_paired_comparison_runs
        SET order_batch_trade_date=:trade_date,
            order_batch_status='preparing',
            candidate_order_count=0,
            incumbent_order_count=0,
            candidate_orders_sha256=NULL,
            incumbent_orders_sha256=NULL,
            updated_at=:updated_at
        WHERE id=:run AND status IN ('preparing','running')
    """), {
        "run": comparison_run_id, "trade_date": trade_date,
        "updated_at": now_shanghai_naive(),
    })
    return "preparing"


def mark_paired_order_batch_side(
    session, *, comparison_run_id: int, trade_date: date, role: str,
    order_count: int, orders_sha256: str,
) -> None:
    if role not in {"candidate", "incumbent"}:
        raise ModelLifecycleError("paired order batch role 无效")
    if (isinstance(order_count, bool) or not isinstance(order_count, int)
            or order_count < 0 or not isinstance(orders_sha256, str)
            or len(orders_sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in orders_sha256)):
        raise ModelLifecycleError("paired order batch digest/count 无效")
    column_count = f"{role}_order_count"
    column_digest = f"{role}_orders_sha256"
    run = session.execute(text("""
        SELECT order_batch_trade_date,order_batch_status
        FROM ml_stock_pool_paired_comparison_runs
        WHERE id=:run FOR UPDATE
    """), {"run": comparison_run_id}).mappings().one_or_none()
    if run is None or run["order_batch_trade_date"] != trade_date:
        raise ModelLifecycleError("paired order batch 日期不匹配")
    if run["order_batch_status"] == "staged":
        existing = session.execute(text(f"""
            SELECT {column_count},{column_digest}
            FROM ml_stock_pool_paired_comparison_runs WHERE id=:run
        """), {"run": comparison_run_id}).mappings().one_or_none()
        if (int(existing[column_count]) != order_count
                or existing[column_digest] != orders_sha256):
            raise ModelLifecycleError("已 staged paired order batch 内容不一致")
        return
    if run["order_batch_status"] != "preparing":
        raise ModelLifecycleError("paired order batch 不处于 preparing 状态")
    existing = session.execute(text(f"""
        SELECT {column_count},{column_digest}
        FROM ml_stock_pool_paired_comparison_runs WHERE id=:run
    """), {"run": comparison_run_id}).mappings().one_or_none()
    if existing[column_digest] is not None:
        if int(existing[column_count]) != order_count or existing[column_digest] != orders_sha256:
            raise ModelLifecycleError("paired order batch role digest 冲突")
        return
    session.execute(text(f"""
        UPDATE ml_stock_pool_paired_comparison_runs
        SET {column_count}=:count,{column_digest}=:digest,updated_at=:updated_at
        WHERE id=:run AND order_batch_status='preparing'
          AND order_batch_trade_date=:trade_date
    """), {
        "count": order_count, "digest": orders_sha256,
        "updated_at": now_shanghai_naive(),
        "run": comparison_run_id, "trade_date": trade_date,
    })


def finalize_paired_order_batch(session, *, comparison_run_id: int, trade_date: date) -> None:
    run = session.execute(text("""
        SELECT order_batch_trade_date,order_batch_status,
               candidate_orders_sha256,incumbent_orders_sha256
        FROM ml_stock_pool_paired_comparison_runs
        WHERE id=:run FOR UPDATE
    """), {"run": comparison_run_id}).mappings().one_or_none()
    if run is None or run["order_batch_trade_date"] != trade_date:
        raise ModelLifecycleError("paired order batch 日期不匹配")
    if run["order_batch_status"] == "staged":
        return
    if (run["order_batch_status"] != "preparing"
            or not run["candidate_orders_sha256"]
            or not run["incumbent_orders_sha256"]):
        raise ModelLifecycleError("candidate/incumbent 双侧订单计划尚未全部提交")
    session.execute(text("""
        UPDATE ml_stock_pool_paired_comparison_runs
        SET order_batch_status='staged',updated_at=:updated_at
        WHERE id=:run AND order_batch_status='preparing'
          AND order_batch_trade_date=:trade_date
          AND candidate_orders_sha256 IS NOT NULL
          AND incumbent_orders_sha256 IS NOT NULL
    """), {
        "updated_at": now_shanghai_naive(),
        "run": comparison_run_id, "trade_date": trade_date,
    })


def mark_paired_order_batch_executed(
    session, *, comparison_run_id: int, trade_date: date,
) -> bool:
    run = session.execute(text("""
        SELECT order_batch_trade_date,order_batch_status
        FROM ml_stock_pool_paired_comparison_runs
        WHERE id=:run FOR UPDATE
    """), {"run": comparison_run_id}).mappings().one_or_none()
    if run is None:
        raise ModelLifecycleError("paired comparison run 不存在")
    if run["order_batch_status"] != "staged":
        return False
    if run["order_batch_trade_date"] > trade_date:
        return False
    session.execute(text("""
        UPDATE ml_stock_pool_paired_comparison_runs
        SET order_batch_status='executed',updated_at=:updated_at
        WHERE id=:run AND order_batch_status='staged'
    """), {"run": comparison_run_id, "updated_at": now_shanghai_naive()})
    return True


def fail_paired_order_batch(session, *, comparison_run_id: int) -> None:
    session.execute(text("""
        UPDATE ml_stock_pool_paired_comparison_runs
        SET order_batch_status='failed',updated_at=:updated_at
        WHERE id=:run AND order_batch_status IN ('none','preparing','staged','executed','failed')
    """), {"run": comparison_run_id, "updated_at": now_shanghai_naive()})
