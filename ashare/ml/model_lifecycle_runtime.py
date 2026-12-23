"""Read-only champion and shadow-candidate resolution for stock-pool inference."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from ashare.ml.artifact_store import load_model_artifact
from ashare.ml.model_lifecycle import ModelLifecycleError


def _validate_horizon_days(horizon_days: int) -> None:
    if (isinstance(horizon_days, bool) or not isinstance(horizon_days, int)
            or not 1 <= horizon_days <= 60):
        raise ModelLifecycleError("模型版本预测周期格式无效")


def _load_version_artifact(session: Session, *, version_id: int, owner_id: str,
                           pool_id: str, horizon_days: int, expected_state: str) -> dict:
    version = session.execute(text("""SELECT owner_id,pool_id,horizon_days,
        model_version,artifact_path,artifact_sha256,state
        FROM ml_stock_pool_model_versions WHERE id=:id"""), {
        "id": version_id,
    }).mappings().one_or_none()
    if version is None:
        raise ModelLifecycleError("模型版本记录不存在")
    stored_horizon = version["horizon_days"]
    _validate_horizon_days(horizon_days)
    _validate_horizon_days(stored_horizon)
    if (str(version["owner_id"]) != str(owner_id) or version["pool_id"] != pool_id
            or stored_horizon != horizon_days
            or version["state"] != expected_state):
        raise ModelLifecycleError("模型账户、股票池或状态校验失败")
    model = load_model_artifact(version["artifact_path"], version["artifact_sha256"])
    if not isinstance(model, dict):
        raise ModelLifecycleError("模型工件内容格式无效")
    if (str(model.get("owner_id")) != str(owner_id)
            or model.get("stock_pool_id") != pool_id
            or model.get("artifact_version") != version["model_version"]
            or model.get("horizon") != horizon_days):
        raise ModelLifecycleError("模型工件身份校验失败")
    from ashare.ml.stock_pool_pipeline import stock_pool_id
    try:
        calculated_pool_id = stock_pool_id(model.get("stock_pool", []), owner_id)
    except (TypeError, ValueError) as exc:
        raise ModelLifecycleError("模型工件股票池内容无效") from exc
    if calculated_pool_id != pool_id:
        raise ModelLifecycleError("模型工件股票池内容与账户绑定不一致")
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint
    minimum_samples = model.get("minimum_samples")
    data_source = model.get("data_source")
    adjust_type = model.get("adjust_type")
    if (isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int)
            or not 100 <= minimum_samples <= 2_000_000
            or not isinstance(data_source, str) or not data_source.strip()
            or not isinstance(adjust_type, str)
            or adjust_type not in {"qfq", "hfq", "none"}):
        raise ModelLifecycleError("模型工件训练管线参数缺失或无效")
    expected_fingerprint = stock_pool_pipeline_fingerprint(
        horizon=horizon_days, minimum_samples=minimum_samples,
        data_source=data_source, adjust_type=adjust_type,
    )
    if model.get("pipeline_fingerprint") != expected_fingerprint:
        raise ModelLifecycleError("模型工件训练/推理 pipeline fingerprint 不匹配")
    deployment_params = model.get("deployment_params")
    if deployment_params is not None:
        if not isinstance(deployment_params, dict):
            raise ModelLifecycleError("模型工件部署参数格式无效")
        probability = deployment_params.get("min_probability")
        top_n = deployment_params.get("top_n")
        if (
            isinstance(probability, bool)
            or not isinstance(probability, (int, float))
            or not 0.0 <= probability <= 1.0
            or isinstance(top_n, bool)
            or not isinstance(top_n, int)
            or not 1 <= top_n <= 1000
        ):
            raise ModelLifecycleError("模型工件部署参数超出允许范围")
    return model


def load_champion_model(
    session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
) -> dict | None:
    """Return the verified champion; None means no lifecycle row exists yet."""
    _validate_horizon_days(horizon_days)
    lifecycle = session.execute(text("""SELECT champion_version_id,rollout_state
        FROM ml_stock_pool_model_lifecycle
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon"""), {
        "owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
    }).mappings().one_or_none()
    if lifecycle is None:
        return None
    version_id = lifecycle["champion_version_id"]
    if version_id is None or lifecycle["rollout_state"] not in {"active", "rolled_back", "shadow"}:
        raise ModelLifecycleError("该股票池尚无可用冠军模型")
    return _load_version_artifact(
        session, version_id=int(version_id), owner_id=owner_id,
        pool_id=pool_id, horizon_days=horizon_days, expected_state="champion",
    )


def load_shadow_candidate_model(
    session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
) -> dict:
    """Return only the candidate currently undergoing a shadow rollout."""
    _validate_horizon_days(horizon_days)
    lifecycle = session.execute(text("""SELECT candidate_version_id,rollout_state
        FROM ml_stock_pool_model_lifecycle
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon"""), {
        "owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
    }).mappings().one_or_none()
    if (lifecycle is None or lifecycle["rollout_state"] != "shadow"
            or lifecycle["candidate_version_id"] is None):
        raise ModelLifecycleError("该股票池当前没有正在灰度验证的候选模型")
    version_id = int(lifecycle["candidate_version_id"])
    model = _load_version_artifact(
        session, version_id=version_id, owner_id=owner_id,
        pool_id=pool_id, horizon_days=horizon_days, expected_state="candidate",
    )
    model["_candidate_version_id"] = version_id
    return model
