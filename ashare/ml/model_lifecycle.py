"""Fail-closed, account-scoped stock-pool model lifecycle primitives."""
from __future__ import annotations
import hashlib, json, math
from datetime import date
from pathlib import Path
from typing import Any, Mapping
from sqlalchemy import text
from sqlalchemy.orm import Session

MIN_CLOSED_TRADES = 30
PROMOTION_OBSERVATION_MIN_NAV_DAYS = 20
MIN_FOLDS = 3
MAX_DRAWDOWN = 0.25
MIN_SHARPE = 0.5
MIN_POSITIVE_FOLD_RATIO = 2 / 3

class ModelLifecycleError(ValueError):
    """Candidate or lifecycle state failed a safety gate."""

def _number(data: Mapping[str, Any], key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ModelLifecycleError(f"评估指标 {key} 缺失或非有限数值")
    return float(value)

def validate_candidate_evaluation(evaluation: Mapping[str, Any], closed_trades: int) -> dict:
    if not isinstance(evaluation, Mapping) or evaluation.get("evaluation_scope") != "walk_forward_oos":
        raise ModelLifecycleError("仅允许 walk-forward 样本外评估")
    if evaluation.get("data_quality_passed") is not True or evaluation.get("point_in_time_fundamentals") is not True:
        raise ModelLifecycleError("数据质量或财务公告日时点校验未通过")
    folds = evaluation.get("fold_count")
    if isinstance(folds, bool) or not isinstance(folds, int) or folds < MIN_FOLDS:
        raise ModelLifecycleError("样本外折数不足")
    if isinstance(closed_trades, bool) or not isinstance(closed_trades, int) or closed_trades < MIN_CLOSED_TRADES:
        raise ModelLifecycleError(f"已平仓交易数不得少于 {MIN_CLOSED_TRADES}")
    metrics = {k: _number(evaluation, k) for k in (
        "sharpe_ratio", "max_drawdown", "net_return", "win_rate",
        "profit_loss_ratio", "positive_fold_ratio",
    )}
    if not MIN_POSITIVE_FOLD_RATIO <= metrics["positive_fold_ratio"] <= 1:
        raise ModelLifecycleError("样本外正收益折次占比不足，策略稳定性未达到晋级门槛")
    if metrics["sharpe_ratio"] < MIN_SHARPE or not 0 <= metrics["max_drawdown"] <= MAX_DRAWDOWN:
        raise ModelLifecycleError("Sharpe 或最大回撤未达到晋级门槛")
    if metrics["net_return"] <= 0 or not 0 <= metrics["win_rate"] <= 1 or metrics["profit_loss_ratio"] <= 0:
        raise ModelLifecycleError("净收益、胜率或盈亏比未达到晋级门槛")
    if evaluation.get("costs_included") is not True:
        raise ModelLifecycleError("评估必须计入佣金、税费和滑点")
    fingerprint = evaluation.get("pipeline_fingerprint")
    if (not isinstance(fingerprint, str) or len(fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in fingerprint)):
        raise ModelLifecycleError("样本外评估缺少可信训练流水线指纹")
    return {**dict(evaluation), **metrics, "closed_trades": closed_trades}

def artifact_sha256(path: str) -> str:
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        raise ModelLifecycleError("模型工件不存在或路径不安全")
    digest = hashlib.sha256()
    with target.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def register_candidate(session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
                       model_version: str, artifact_path: str, evaluation: Mapping[str, Any],
                       closed_trades: int) -> int:
    if not owner_id or len(pool_id) != 16 or not model_version:
        raise ModelLifecycleError("模型生命周期标识无效")
    checked = validate_candidate_evaluation(evaluation, closed_trades)
    sha = artifact_sha256(artifact_path)
    try:
        artifact = json.loads(Path(artifact_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ModelLifecycleError("候选模型工件无法读取或不是有效 JSON") from exc
    minimum_samples = artifact.get("minimum_samples", 1000)
    data_source = artifact.get("data_source", "baostock")
    adjust_type = artifact.get("adjust_type", "qfq")
    deployment = artifact.get("deployment_params")
    top_n = deployment.get("top_n") if isinstance(deployment, dict) else None
    threshold = deployment.get("min_probability") if isinstance(deployment, dict) else None
    if (isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int)
            or not 100 <= minimum_samples <= 2_000_000
            or not isinstance(data_source, str) or not data_source.strip()
            or not isinstance(adjust_type, str) or adjust_type not in {"qfq", "hfq", "none"}
            or isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 100
            or isinstance(threshold, bool) or not isinstance(threshold, (int, float))
            or not math.isfinite(float(threshold)) or not 0 <= threshold <= 1):
        raise ModelLifecycleError("候选模型训练或部署参数无效")
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint
    expected_fingerprint = stock_pool_pipeline_fingerprint(
        horizon=horizon_days, minimum_samples=minimum_samples,
        data_source=data_source, adjust_type=adjust_type,
    )
    expected_policy = {
        "frequency": "daily",
        "window_calendar_days": 240,
        "as_of_cutoff": "signal_date_inclusive",
        "future_rows": "forbidden",
        "fundamental_source": "baostock_financial",
        "fundamental_announcement_join": "strictly_before_signal_date",
        "fundamental_missing_values": "zero_after_point_in_time_join",
    }
    from ashare.ml.stock_pool_pipeline import stock_pool_id
    try:
        calculated_pool_id = stock_pool_id(artifact.get("stock_pool", []), owner_id)
    except (TypeError, ValueError) as exc:
        raise ModelLifecycleError("候选模型股票池内容无效") from exc
    if calculated_pool_id != pool_id:
        raise ModelLifecycleError("候选模型股票池内容与生命周期范围不一致")
    if (artifact.get("pipeline_fingerprint") != expected_fingerprint
            or checked["pipeline_fingerprint"] != expected_fingerprint
            or artifact.get("training_policy") != expected_policy
            or str(artifact.get("owner_id")) != str(owner_id)
            or artifact.get("stock_pool_id") != pool_id
            or artifact.get("horizon") != horizon_days
            or artifact.get("artifact_version") != model_version
            or artifact.get("deployment_policy") != "median_of_successful_walk_forward_fold_params"
            or checked.get("deployment_params") != deployment
            or checked.get("deployment_policy") != artifact.get("deployment_policy")
            or artifact.get("oos_evaluation") != checked):
        raise ModelLifecycleError("样本外评估与候选模型工件身份、训练流水线或部署参数不一致")
    evaluation_json = json.dumps(checked, ensure_ascii=False, allow_nan=False, sort_keys=True)
    inserted = session.execute(text("""INSERT INTO ml_stock_pool_model_versions
      (owner_id,pool_id,horizon_days,model_version,artifact_path,artifact_sha256,evaluation_json,closed_trades,state)
      VALUES (:owner,:pool,:horizon,:version,:path,:sha,:evaluation,:trades,'candidate')
      ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)"""), {
      "owner":str(owner_id),"pool":pool_id,"horizon":horizon_days,"version":model_version,
      "path":str(Path(artifact_path).resolve()),"sha":sha,
      "evaluation":evaluation_json,"trades":closed_trades})
    version_id = inserted.lastrowid
    if version_id is None:
        raise ModelLifecycleError("模型版本登记未返回数据库主键")
    existing = session.execute(text("""SELECT artifact_sha256,evaluation_json,state
      FROM ml_stock_pool_model_versions WHERE id=:id FOR UPDATE"""),
      {"id": int(version_id)}).mappings().one()
    stored_evaluation = existing["evaluation_json"]
    if isinstance(stored_evaluation, str):
        try:
            stored_evaluation = json.loads(stored_evaluation)
        except ValueError as exc:
            raise ModelLifecycleError("已登记候选评估 JSON 损坏") from exc
    if (existing["artifact_sha256"] != sha
            or stored_evaluation != checked
            or existing["state"] not in {"candidate", "champion", "previous"}):
        raise ModelLifecycleError("重复模型版本与已登记候选证据冲突")
    return int(version_id)

def _lifecycle(session: Session, owner_id: str, pool_id: str, horizon_days: int):
    return session.execute(text("""SELECT * FROM ml_stock_pool_model_lifecycle
      WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon FOR UPDATE"""),
      {"owner":str(owner_id),"pool":pool_id,"horizon":horizon_days}).mappings().one_or_none()

def _assert_rollback_postconditions(
    session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
    expected_state: str, expected_champion_version_id: int | None,
    expected_previous_version_id: int | None = None,
) -> None:
    """Verify rollback pointers and that the restored artifact is loadable."""
    row = session.execute(text("""
        SELECT champion_version_id,previous_version_id,candidate_version_id,rollout_state
        FROM ml_stock_pool_model_lifecycle
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
        FOR UPDATE
    """), {"owner": str(owner_id), "pool": pool_id,
           "horizon": horizon_days}).mappings().one_or_none()
    if (row is None or row["rollout_state"] != expected_state
            or row["candidate_version_id"] is not None
            or (int(row["previous_version_id"]) if row["previous_version_id"] is not None else None)
            != expected_previous_version_id
            or (int(row["champion_version_id"]) if row["champion_version_id"] is not None else None)
            != expected_champion_version_id):
        raise ModelLifecycleError("回滚后生命周期状态校验失败")
    if expected_champion_version_id is not None:
        # Resolve through the same immutable-artifact gate used by inference.
        # This catches missing, tampered, wrong-owner, or wrong-pool restore targets.
        from ashare.ml.model_lifecycle_runtime import load_champion_model
        restored = load_champion_model(
            session, owner_id=str(owner_id), pool_id=pool_id,
            horizon_days=horizon_days,
        )
        if not isinstance(restored, dict):
            raise ModelLifecycleError("回滚后冠军模型无法加载")
    elif row["champion_version_id"] is not None:
        raise ModelLifecycleError("安全停用状态仍绑定冠军模型")


def _version(session: Session, version_id: int, owner_id: str, pool_id: str, horizon_days: int):
    row=session.execute(text("""SELECT * FROM ml_stock_pool_model_versions WHERE id=:id
      AND owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon FOR UPDATE"""),
      {"id":version_id,"owner":str(owner_id),"pool":pool_id,"horizon":horizon_days}).mappings().one_or_none()
    if row is None: raise ModelLifecycleError("模型版本不存在")
    if artifact_sha256(row["artifact_path"]) != row["artifact_sha256"]:
        raise ModelLifecycleError("模型工件 SHA-256 校验失败")
    return row

def _audit_key(owner_id, pool_id, horizon_days, key):
    return hashlib.sha256(f"{owner_id}:{pool_id}:{horizon_days}:{key}".encode()).hexdigest()


def _prior_action(session, owner_id, pool_id, horizon_days, key, *, current_read: bool = False):
    digest = _audit_key(owner_id, pool_id, horizon_days, key)
    lock_clause = " FOR UPDATE" if current_read else ""
    return session.execute(text("""SELECT action, from_version_id, to_version_id, snapshot_json
      FROM ml_stock_pool_model_audit WHERE owner_id=:owner AND idempotency_key=:key""" + lock_clause),
      {"owner": str(owner_id), "key": digest}).mappings().one_or_none()


def _audit(session, owner_id, pool_id, horizon_days, action, old_id, new_id, reason, snapshot, key):
    digest = _audit_key(owner_id, pool_id, horizon_days, key)
    session.execute(text("""INSERT INTO ml_stock_pool_model_audit
      (owner_id,pool_id,horizon_days,action,from_version_id,to_version_id,reason,snapshot_json,idempotency_key)
      VALUES (:owner,:pool,:horizon,:action,:old,:new,:reason,:snapshot,:key)"""),
      {"owner":str(owner_id),"pool":pool_id,"horizon":horizon_days,"action":action,
       "old":old_id,"new":new_id,"reason":reason[:1000],"snapshot":snapshot,"key":digest})

def begin_shadow_rollout(session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
                         candidate_version_id: int, reason: str = "通过样本外晋级门槛") -> dict:
    prior = _prior_action(session, owner_id, pool_id, horizon_days, f"shadow:{candidate_version_id}")
    if prior is not None:
        if prior["action"] != "shadow_started" or prior["to_version_id"] != candidate_version_id:
            raise ModelLifecycleError("灰度幂等键与既有操作冲突")
        current = _lifecycle(session, owner_id, pool_id, horizon_days)
        if (current is None or current["rollout_state"] != "shadow"
                or current["candidate_version_id"] != candidate_version_id):
            raise ModelLifecycleError("该候选灰度已结束，拒绝返回过期的 shadow 状态")
        return {"state": "shadow", "candidate_version_id": candidate_version_id,
                "idempotent_replay": True}
    session.execute(text("""INSERT INTO ml_stock_pool_model_lifecycle(owner_id,pool_id,horizon_days)
      VALUES (:owner,:pool,:horizon) ON DUPLICATE KEY UPDATE owner_id=VALUES(owner_id)"""),
      {"owner":str(owner_id),"pool":pool_id,"horizon":horizon_days})
    state=_lifecycle(session,owner_id,pool_id,horizon_days)
    # Another request with the same key may have committed while this request
    # waited for the lifecycle row lock. Re-read the audit with a locking current-read after acquiring
    # that lock, avoiding a stale REPEATABLE READ snapshot.
    prior = _prior_action(session, owner_id, pool_id, horizon_days, f"shadow:{candidate_version_id}", current_read=True)
    if prior is not None:
        if prior["action"] != "shadow_started" or prior["to_version_id"] != candidate_version_id:
            raise ModelLifecycleError("灰度幂等键与既有操作冲突")
        if (state is None or state["rollout_state"] != "shadow"
                or state["candidate_version_id"] != candidate_version_id):
            raise ModelLifecycleError("该候选灰度已结束，拒绝返回过期的 shadow 状态")
        return {"state": "shadow", "candidate_version_id": candidate_version_id,
                "idempotent_replay": True}
    candidate=_version(session,candidate_version_id,owner_id,pool_id,horizon_days)
    if (state is None or candidate is None or candidate["state"] != "candidate"
            or state["rollout_state"] == "shadow"):
        raise ModelLifecycleError("候选状态无效或已有灰度任务")
    session.execute(text("""UPDATE ml_stock_pool_model_lifecycle SET candidate_version_id=:candidate,
      rollout_state='shadow',rollout_started_at=CURRENT_TIMESTAMP(6),version=version+1
      WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon"""),
      {"candidate":candidate_version_id,"owner":str(owner_id),"pool":pool_id,"horizon":horizon_days})
    _audit(session,owner_id,pool_id,horizon_days,"shadow_started",state["champion_version_id"],
      candidate_version_id,reason,candidate["evaluation_json"],f"shadow:{candidate_version_id}")
    return {"state":"shadow","candidate_version_id":candidate_version_id,
            "champion_version_id":state["champion_version_id"]}


def _validate_paired_comparison_payload(
    observation: Mapping[str, Any], *,
    candidate_version_id: int,
    incumbent_version_id: int | None,
) -> None:
    """Require a passed paired baseline whenever an incumbent exists."""
    if incumbent_version_id is None:
        return
    paired = observation.get("paired_comparison")
    if not isinstance(paired, Mapping):
        raise ModelLifecycleError("存在 incumbent 时晋级必须提供同期 paired comparison 证据")
    run_id = paired.get("comparison_run_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        raise ModelLifecycleError("paired comparison run identity 无效")
    for key, expected in (
        ("candidate_version_id", candidate_version_id),
        ("incumbent_version_id", incumbent_version_id),
    ):
        value = paired.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value != expected:
            raise ModelLifecycleError("paired comparison 候选/冠军版本与生命周期指针不一致")
    relative = paired.get("relative_gate")
    if (not isinstance(relative, Mapping)
            or relative.get("passed") is not True
            or relative.get("status") != "passed"
            or relative.get("comparison_policy") != "zero_tolerance_non_regression"):
        raise ModelLifecycleError("paired comparison 相对非退化门禁未通过")
    paired_days = relative.get("observation_days")
    if (isinstance(paired_days, bool) or not isinstance(paired_days, int)
            or paired_days < PROMOTION_OBSERVATION_MIN_NAV_DAYS):
        raise ModelLifecycleError("paired comparison 完整配对交易日不足 20 天")
    metrics_by_role = {}
    for role in ("candidate_metrics", "incumbent_metrics"):
        metrics = paired.get(role)
        if not isinstance(metrics, Mapping):
            raise ModelLifecycleError(f"paired comparison 缺少 {role}")
        metrics_by_role[role] = {
            key: _number(metrics, key)
            for key in ("net_return", "sharpe_ratio", "max_drawdown")
        }
        if not -1 < metrics_by_role[role]["net_return"]:
            raise ModelLifecycleError(f"paired comparison {role} net_return 无效")
        if not 0 <= metrics_by_role[role]["max_drawdown"] <= 1:
            raise ModelLifecycleError(f"paired comparison {role} max_drawdown 无效")
    candidate = metrics_by_role["candidate_metrics"]
    incumbent = metrics_by_role["incumbent_metrics"]
    expected_checks = {
        "net_return": candidate["net_return"] >= incumbent["net_return"],
        "sharpe_ratio": candidate["sharpe_ratio"] >= incumbent["sharpe_ratio"],
        "max_drawdown": candidate["max_drawdown"] <= incumbent["max_drawdown"],
    }
    checks = relative.get("checks")
    if (not isinstance(checks, Mapping)
            or any(checks.get(key) is not passed for key, passed in expected_checks.items())
            or not all(expected_checks.values())):
        raise ModelLifecycleError("paired comparison 指标与零容忍非退化判定不一致")



def _require_paired_comparison_evidence(
    session: Session,
    observation: Mapping[str, Any], *,
    owner_id: str,
    pool_id: str,
    horizon_days: int,
    candidate_version_id: int,
    incumbent_version_id: int | None,
    lifecycle_state: str,
) -> dict | None:
    """Reload paired evidence from MySQL; never trust caller-supplied metrics."""
    if incumbent_version_id is None:
        return None
    paired = observation.get("paired_comparison")
    if not isinstance(paired, Mapping):
        raise ModelLifecycleError("存在 incumbent 时晋级必须提供同期 paired comparison 证据")
    run_id = paired.get("comparison_run_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        raise ModelLifecycleError("paired comparison run identity 无效")
    through_value = paired.get("through_trade_date")
    if not isinstance(through_value, str):
        raise ModelLifecycleError("paired comparison 缺少明确统计截止交易日")
    try:
        through_date = date.fromisoformat(through_value)
    except ValueError as exc:
        raise ModelLifecycleError("paired comparison 统计截止交易日无效") from exc
    run = session.execute(text("""
        SELECT r.id,r.candidate_version_id,r.incumbent_version_id,r.status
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
        JOIN ml_stock_pool_rollout_accounts b
          ON b.owner_id=r.owner_id AND b.pool_id=r.pool_id
         AND b.horizon_days=r.horizon_days
         AND b.candidate_version_id=r.candidate_version_id
         AND b.account_id=c.account_id
        WHERE r.id=:run AND r.owner_id=:owner AND r.pool_id=:pool
          AND r.horizon_days=:horizon AND r.candidate_version_id=:candidate
          AND r.incumbent_version_id=:incumbent
          AND (
            (:lifecycle_state='shadow' AND l.rollout_state='shadow'
             AND l.candidate_version_id=:candidate
             AND l.champion_version_id=:incumbent)
            OR
            (:lifecycle_state='active' AND l.rollout_state='active'
             AND l.champion_version_id=:candidate
             AND l.previous_version_id=:incumbent)
          )
        FOR UPDATE
    """), {
        "run": run_id, "owner": str(owner_id), "pool": pool_id,
        "horizon": horizon_days, "candidate": candidate_version_id,
        "incumbent": incumbent_version_id, "lifecycle_state": lifecycle_state,
    }).mappings().one_or_none()
    if run is None or run["status"] not in {"running", "completed"}:
        raise ModelLifecycleError("paired comparison MySQL run 与当前生命周期身份不匹配或未运行")
    from ashare.ml.model_lifecycle_comparison import load_paired_comparison_metrics
    metrics = load_paired_comparison_metrics(
        session, comparison_run_id=run_id,
        through_trade_date=through_date,
        minimum_observations=PROMOTION_OBSERVATION_MIN_NAV_DAYS,
    )
    verified = {
        "comparison_run_id": run_id,
        "candidate_version_id": candidate_version_id,
        "incumbent_version_id": incumbent_version_id,
        "through_trade_date": through_date.isoformat(),
        "observation_days": metrics["relative_gate"]["observation_days"],
        "relative_gate": metrics["relative_gate"],
        "candidate_metrics": metrics["candidate_metrics"],
        "incumbent_metrics": metrics["incumbent_metrics"],
    }
    _validate_paired_comparison_payload(
        {"paired_comparison": verified},
        candidate_version_id=candidate_version_id,
        incumbent_version_id=incumbent_version_id,
    )
    return verified


def complete_shadow_rollout(session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
                            observation: Mapping[str, Any],
                            expected_candidate_version_id: int,
                            reason: str = "灰度观察通过") -> dict:
    state_before = _lifecycle(session, owner_id, pool_id, horizon_days)
    candidate_id = state_before["candidate_version_id"] if state_before is not None else None
    if candidate_id is None and state_before is not None and state_before["rollout_state"] == "active":
        prior = session.execute(text("""SELECT from_version_id, to_version_id FROM ml_stock_pool_model_audit
          WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon AND action='promoted'
          ORDER BY created_at DESC, id DESC LIMIT 1"""),
          {"owner": str(owner_id), "pool": pool_id, "horizon": horizon_days}).mappings().one_or_none()
        if (prior is not None and state_before["champion_version_id"] == prior["to_version_id"]
                and int(prior["to_version_id"]) == int(expected_candidate_version_id)):
            return {"state": "active", "champion_version_id": prior["to_version_id"],
                    "previous_version_id": prior["from_version_id"], "idempotent_replay": True}
    if (state_before is None or state_before["rollout_state"] != "shadow"
            or candidate_id is None
            or int(candidate_id) != int(expected_candidate_version_id)):
        return {"state": state_before["rollout_state"] if state_before else "inactive",
                "champion_version_id": state_before["champion_version_id"] if state_before else None,
                "stale": True}
    if candidate_id is not None:
        prior = _prior_action(session, owner_id, pool_id, horizon_days, f"promote:{candidate_id}")
        if prior is not None:
            if prior["action"] != "promoted" or prior["to_version_id"] != candidate_id:
                raise ModelLifecycleError("晋级幂等键与既有操作冲突")
            return {"state": "active", "champion_version_id": candidate_id,
                    "previous_version_id": prior["from_version_id"], "idempotent_replay": True}
    verified_paired = _require_paired_comparison_evidence(
        session, observation,
        owner_id=str(owner_id), pool_id=pool_id, horizon_days=horizon_days,
        candidate_version_id=int(candidate_id),
        incumbent_version_id=(
            int(state_before["champion_version_id"])
            if state_before["champion_version_id"] is not None else None
        ),
        lifecycle_state="shadow",
    )
    if verified_paired is not None:
        observation = {**observation, "paired_comparison": verified_paired}
    if observation.get("data_quality_passed") is not True or observation.get("execution_healthy") is not True:
        raise ModelLifecycleError("灰度数据质量或模拟执行监控未通过")
    observation_days = observation.get("observation_days")
    if (isinstance(observation_days, bool) or not isinstance(observation_days, int)
            or observation_days < 20):
        raise ModelLifecycleError("灰度净值有效观察日不得少于 20 个交易日")
    if (observation.get("mark_to_market") is not True
            or observation.get("source") != "verified_paper_ledger_and_daily_bars"):
        raise ModelLifecycleError("晋级必须使用可核验模拟账本与真实行情重建的净值证据")
    if isinstance(observation.get("closed_trades"), bool) or not isinstance(observation.get("closed_trades"), int) or observation["closed_trades"] < MIN_CLOSED_TRADES:
        raise ModelLifecycleError("灰度观察期已平仓交易数不足")
    if _number(observation, "sharpe_ratio") < MIN_SHARPE or _number(observation, "net_return") <= 0:
        raise ModelLifecycleError("灰度期风险收益表现未达到晋级门槛")
    if not 0 <= _number(observation,"max_drawdown") <= MAX_DRAWDOWN:
        raise ModelLifecycleError("灰度期最大回撤触发回滚阈值")
    state=_lifecycle(session,owner_id,pool_id,horizon_days)
    if state is None or state["rollout_state"] != "shadow" or state["candidate_version_id"] is None:
        raise ModelLifecycleError("没有待完成的灰度候选模型")
    candidate=_version(session,state["candidate_version_id"],owner_id,pool_id,horizon_days)
    if candidate["state"] != "candidate":
        raise ModelLifecycleError("待晋级候选模型状态异常")
    old=state["champion_version_id"]
    if old is not None:
        previous_champion = _version(session, old, owner_id, pool_id, horizon_days)
        if previous_champion["state"] != "champion":
            raise ModelLifecycleError("当前冠军模型状态异常，拒绝晋级")
        session.execute(text("UPDATE ml_stock_pool_model_versions SET state='previous' WHERE id=:id AND state='champion'"),{"id":old})
    session.execute(text("UPDATE ml_stock_pool_model_versions SET state='champion' WHERE id=:id AND state='candidate'"),{"id":candidate["id"]})
    session.execute(text("""UPDATE ml_stock_pool_model_lifecycle SET previous_version_id=:old,
      champion_version_id=:new,candidate_version_id=NULL,rollout_state='active',version=version+1
      WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon"""),
      {"old":old,"new":candidate["id"],"owner":str(owner_id),"pool":pool_id,"horizon":horizon_days})
    _audit(session,owner_id,pool_id,horizon_days,"promoted",old,candidate["id"],reason,
      json.dumps(dict(observation),ensure_ascii=False,allow_nan=False),f"promote:{candidate['id']}")
    return {"state":"active","champion_version_id":candidate["id"],"previous_version_id":old}

def rollback_champion(session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
                      reason: str, idempotency_key: str,
                      expected_candidate_version_id: int | None = None,
                      expected_champion_version_id: int | None = None,
                      expected_previous_version_id: int | None = None) -> dict:
    if not reason.strip() or not idempotency_key.strip():
        raise ModelLifecycleError("回滚原因和幂等键不能为空")
    prior = _prior_action(session, owner_id, pool_id, horizon_days, idempotency_key)
    if prior is not None:
        if prior["action"] != "rollback":
            raise ModelLifecycleError("回滚幂等键与既有操作冲突")
        restored=prior["to_version_id"]
        current = _lifecycle(session, owner_id, pool_id, horizon_days)
        snapshot = prior.get("snapshot_json")
        if isinstance(snapshot, str):
            try:
                snapshot = json.loads(snapshot)
            except ValueError:
                snapshot = {}
        if isinstance(snapshot, Mapping) and "incumbent_preserved" in snapshot:
            expected_state = "active" if restored is not None else "safe_disabled"
            expected_previous = snapshot.get("previous_version_preserved")
            if (current is None or current["rollout_state"] != expected_state
                    or current["champion_version_id"] != restored
                    or current["previous_version_id"] != expected_previous):
                raise ModelLifecycleError("该回滚已被后续生命周期操作取代，拒绝返回过期状态")
        else:
            expected_state = "rolled_back" if restored is not None else "safe_disabled"
            if (current is None or current["rollout_state"] != expected_state
                    or current["champion_version_id"] != restored):
                raise ModelLifecycleError("该回滚已被后续生命周期操作取代，拒绝返回过期状态")
        _assert_rollback_postconditions(
            session, owner_id=owner_id, pool_id=pool_id, horizon_days=horizon_days,
            expected_state=current["rollout_state"],
            expected_champion_version_id=restored,
            expected_previous_version_id=(
                snapshot.get("previous_version_preserved")
                if isinstance(snapshot, Mapping) and "incumbent_preserved" in snapshot
                else None
            ),
        )
        return {"state":current["rollout_state"], "champion_version_id":restored,
                "idempotent_replay":True}
    state=_lifecycle(session,owner_id,pool_id,horizon_days)
    # A competing request may have inserted this idempotency key while we
    # waited on the lifecycle row. Recheck with a locking current-read under the row lock before mutating
    # champion state; otherwise a retry could roll back a second generation.
    prior = _prior_action(session, owner_id, pool_id, horizon_days, idempotency_key, current_read=True)
    if prior is not None:
        if prior["action"] != "rollback":
            raise ModelLifecycleError("回滚幂等键与既有操作冲突")
        restored = prior["to_version_id"]
        snapshot = prior.get("snapshot_json")
        if isinstance(snapshot, str):
            try:
                snapshot = json.loads(snapshot)
            except ValueError:
                snapshot = {}
        if isinstance(snapshot, Mapping) and "incumbent_preserved" in snapshot:
            expected_state = "active" if restored is not None else "safe_disabled"
            expected_previous = snapshot.get("previous_version_preserved")
            if (state is None or state["rollout_state"] != expected_state
                    or state["champion_version_id"] != restored
                    or state["previous_version_id"] != expected_previous):
                raise ModelLifecycleError("该回滚已被后续生命周期操作取代，拒绝返回过期状态")
        else:
            expected_state = "rolled_back" if restored is not None else "safe_disabled"
            if (state is None or state["rollout_state"] != expected_state
                    or state["champion_version_id"] != restored):
                raise ModelLifecycleError("该回滚已被后续生命周期操作取代，拒绝返回过期状态")
        _assert_rollback_postconditions(
            session, owner_id=owner_id, pool_id=pool_id, horizon_days=horizon_days,
            expected_state=state["rollout_state"],
            expected_champion_version_id=restored,
            expected_previous_version_id=(
                snapshot.get("previous_version_preserved")
                if isinstance(snapshot, Mapping) and "incumbent_preserved" in snapshot
                else None
            ),
        )
        return {"state": state["rollout_state"], "champion_version_id": restored,
                "idempotent_replay": True}
    if state is None: raise ModelLifecycleError("股票池生命周期不存在")
    if expected_candidate_version_id is not None and expected_champion_version_id is not None:
        raise ModelLifecycleError("回滚不能同时指定候选版本和当前冠军版本")
    if expected_champion_version_id is not None:
        if (state["rollout_state"] != "active"
                or state["champion_version_id"] is None
                or int(state["champion_version_id"]) != int(expected_champion_version_id)
                or int(state["previous_version_id"] or 0) != int(expected_previous_version_id or 0)):
            return {"state": state["rollout_state"], "stale": True,
                    "champion_version_id": state["champion_version_id"]}
    if expected_candidate_version_id is not None:
        if expected_candidate_version_id == -1:
            candidate_snapshot_matches = (
                state["rollout_state"] == "shadow"
                and state["candidate_version_id"] is None
            )
        else:
            candidate_snapshot_matches = (
                state["rollout_state"] == "shadow"
                and state["candidate_version_id"] is not None
                and int(state["candidate_version_id"]) == int(expected_candidate_version_id)
            )
        if not candidate_snapshot_matches:
            return {"state": state["rollout_state"], "stale": True,
                    "champion_version_id": state["champion_version_id"]}
    old,new=state["champion_version_id"],state["previous_version_id"]
    # A failed shadow candidate has never replaced the incumbent champion.
    # Reject only that candidate and keep the currently served champion intact;
    # rolling the incumbent back here would unnecessarily downgrade production
    # inference whenever a candidate fails its shadow checks.
    if state["rollout_state"] == "shadow":
        candidate_id = state["candidate_version_id"]
        if old is not None:
            current_champion = _version(session, old, owner_id, pool_id, horizon_days)
            if current_champion is None or current_champion["state"] != "champion":
                raise ModelLifecycleError("当前冠军模型状态异常，拒绝回滚")
        if candidate_id is not None:
            rejected_candidate = _version(
                session, candidate_id, owner_id, pool_id, horizon_days,
            )
            if rejected_candidate is None or rejected_candidate["state"] != "candidate":
                raise ModelLifecycleError("待回滚候选模型状态异常")
            session.execute(text(
                "UPDATE ml_stock_pool_model_versions SET state='rejected' "
                "WHERE id=:id AND state='candidate'"
            ), {"id": candidate_id})
        preserved_state = "active" if old is not None else "safe_disabled"
        session.execute(text("""UPDATE ml_stock_pool_model_lifecycle
          SET candidate_version_id=NULL,rollout_state=:rollout,version=version+1
          WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon"""),
          {"rollout": preserved_state, "owner": str(owner_id),
           "pool": pool_id, "horizon": horizon_days})
        snapshot = json.dumps({
            "candidate_rejected": candidate_id,
            "incumbent_preserved": old,
            "previous_version_preserved": new,
        }, ensure_ascii=False, allow_nan=False)
        _audit(session, owner_id, pool_id, horizon_days, "rollback",
               candidate_id, old, reason, snapshot, idempotency_key)
        _assert_rollback_postconditions(
            session, owner_id=owner_id, pool_id=pool_id, horizon_days=horizon_days,
            expected_state=preserved_state, expected_champion_version_id=old,
            expected_previous_version_id=new,
        )
        return {"state": preserved_state, "champion_version_id": old}

    if old is not None:
        current_champion = _version(session, old, owner_id, pool_id, horizon_days)
        if current_champion["state"] != "champion":
            raise ModelLifecycleError("当前冠军模型状态异常，拒绝回滚")
    if new is not None:
        previous=_version(session,new,owner_id,pool_id,horizon_days)
        if previous is None or previous["state"] not in {"previous","champion"}: raise ModelLifecycleError("前一 champion 状态异常")
        session.execute(text("UPDATE ml_stock_pool_model_versions SET state='champion' WHERE id=:id"),{"id":new})
    if old is not None:
        session.execute(text("UPDATE ml_stock_pool_model_versions SET state='rolled_back' WHERE id=:id"),{"id":old})
    session.execute(text("""UPDATE ml_stock_pool_model_lifecycle SET champion_version_id=:new,
      previous_version_id=NULL,candidate_version_id=NULL,rollout_state=:rollout,version=version+1
      WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon"""),
      {"new":new,"rollout":"rolled_back" if new is not None else "safe_disabled",
       "owner":str(owner_id),"pool":pool_id,"horizon":horizon_days})
    _audit(session,owner_id,pool_id,horizon_days,"rollback",old,new,reason,
      json.dumps({"safe_disabled":new is None}),idempotency_key)
    restored_state = "rolled_back" if new is not None else "safe_disabled"
    _assert_rollback_postconditions(
        session, owner_id=owner_id, pool_id=pool_id, horizon_days=horizon_days,
        expected_state=restored_state, expected_champion_version_id=new,
    )
    return {"state":restored_state,"champion_version_id":new}


def complete_champion_observation(
    session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
    expected_champion_version_id: int, expected_previous_version_id: int | None,
    observation: Mapping[str, Any], reason: str = "晋级后观察期通过",
) -> dict:
    """Finalize post-promotion observation and retire previous-champion rollback eligibility."""
    if (observation.get("data_quality_passed") is not True
            or observation.get("execution_healthy") is not True
            or observation.get("mark_to_market") is not True
            or observation.get("source") != "verified_paper_ledger_and_daily_bars"):
        raise ModelLifecycleError("晋级后观察期数据质量或执行完整性未通过")
    days = observation.get("observation_days")
    if isinstance(days, bool) or not isinstance(days, int) or days < PROMOTION_OBSERVATION_MIN_NAV_DAYS:
        raise ModelLifecycleError("晋级后观察期净值有效交易日不得少于 20 个")
    trades = observation.get("closed_trades")
    if isinstance(trades, bool) or not isinstance(trades, int) or trades < MIN_CLOSED_TRADES:
        raise ModelLifecycleError("晋级后观察期已平仓交易数不足")
    if (_number(observation, "net_return") <= 0
            or _number(observation, "sharpe_ratio") < MIN_SHARPE
            or not 0 <= _number(observation, "max_drawdown") <= MAX_DRAWDOWN):
        raise ModelLifecycleError("晋级后观察期风险收益表现未达到稳定门槛")

    key = f"promotion-observation-complete:{expected_champion_version_id}"
    prior = _prior_action(session, owner_id, pool_id, horizon_days, key)
    if prior is not None:
        if prior["action"] != "promotion_observation_done" or int(prior["to_version_id"]) != int(expected_champion_version_id):
            raise ModelLifecycleError("晋级后观察完成幂等键与既有操作冲突")
        current = _lifecycle(session, owner_id, pool_id, horizon_days)
        if (current is None or current["rollout_state"] != "active"
                or int(current["champion_version_id"] or 0) != int(expected_champion_version_id)
                or current["previous_version_id"] is not None):
            raise ModelLifecycleError("晋级后观察完成已被后续生命周期操作取代")
        return {"state": "active", "champion_version_id": expected_champion_version_id,
                "idempotent_replay": True}

    state = _lifecycle(session, owner_id, pool_id, horizon_days)
    prior = _prior_action(session, owner_id, pool_id, horizon_days, key, current_read=True)
    if prior is not None:
        if prior["action"] != "promotion_observation_done" or int(prior["to_version_id"]) != int(expected_champion_version_id):
            raise ModelLifecycleError("晋级后观察完成幂等键与既有操作冲突")
        if (state is None or state["rollout_state"] != "active"
                or int(state["champion_version_id"] or 0) != int(expected_champion_version_id)
                or state["previous_version_id"] is not None):
            raise ModelLifecycleError("晋级后观察完成已被后续生命周期操作取代")
        return {"state": "active", "champion_version_id": expected_champion_version_id,
                "idempotent_replay": True}
    if (state is None or state["rollout_state"] != "active"
            or int(state["champion_version_id"] or 0) != int(expected_champion_version_id)
            or int(state["previous_version_id"] or 0) != int(expected_previous_version_id or 0)):
        return {"state": state["rollout_state"] if state else "inactive", "stale": True}

    verified_paired = _require_paired_comparison_evidence(
        session, observation,
        owner_id=str(owner_id), pool_id=pool_id, horizon_days=horizon_days,
        candidate_version_id=int(expected_champion_version_id),
        incumbent_version_id=(
            int(expected_previous_version_id)
            if expected_previous_version_id is not None else None
        ),
        lifecycle_state="active",
    )
    if verified_paired is not None:
        observation = {**observation, "paired_comparison": verified_paired}

    champion = _version(session, expected_champion_version_id, owner_id, pool_id, horizon_days)
    previous = (
        _version(session, expected_previous_version_id, owner_id, pool_id, horizon_days)
        if expected_previous_version_id is not None else None
    )
    if (champion["state"] != "champion"
            or (previous is not None and previous["state"] != "previous")):
        raise ModelLifecycleError("晋级后观察期模型版本状态不一致")
    changed = session.execute(text("""
        UPDATE ml_stock_pool_model_lifecycle
        SET previous_version_id=NULL,version=version+1
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
          AND rollout_state='active' AND champion_version_id=:champion
          AND previous_version_id <=> :previous
    """), {"owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
           "champion": expected_champion_version_id,
           "previous": expected_previous_version_id})
    if changed.rowcount != 1:
        raise ModelLifecycleError("晋级后观察期完成状态发生并发变化")
    _audit(
        session, owner_id, pool_id, horizon_days,
        "promotion_observation_done", expected_previous_version_id,
        expected_champion_version_id, reason,
        json.dumps(dict(observation), ensure_ascii=False, allow_nan=False), key,
    )
    return {"state": "active", "champion_version_id": expected_champion_version_id}
