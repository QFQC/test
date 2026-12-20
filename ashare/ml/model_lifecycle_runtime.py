"""Read-only champion resolution for stock-pool inference."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from ashare.ml.artifact_store import load_model_artifact
from ashare.ml.model_lifecycle import ModelLifecycleError


def load_champion_model(
    session: Session, *, owner_id: str, pool_id: str, horizon_days: int,
) -> dict | None:
    """Return the verified champion; None means no lifecycle row exists yet.

    An existing lifecycle row without a valid champion fails closed. Callers
    must not fall back to a mutable legacy artifact in that case.
    """
    lifecycle = session.execute(text("""SELECT champion_version_id, rollout_state
        FROM ml_stock_pool_model_lifecycle
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon"""), {
        "owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
    }).mappings().one_or_none()
    if lifecycle is None:
        return None
    version_id = lifecycle["champion_version_id"]
    if version_id is None or lifecycle["rollout_state"] not in {"active", "rolled_back"}:
        raise ModelLifecycleError("该股票池尚无可用冠军模型")
    version = session.execute(text("""SELECT owner_id, pool_id, horizon_days,
        model_version, artifact_path, artifact_sha256, state
        FROM ml_stock_pool_model_versions WHERE id=:id"""), {
        "id": version_id,
    }).mappings().one_or_none()
    if version is None:
        raise ModelLifecycleError("冠军模型版本记录不存在")
    if (str(version["owner_id"]) != str(owner_id) or version["pool_id"] != pool_id
            or int(version["horizon_days"]) != horizon_days or version["state"] != "champion"):
        raise ModelLifecycleError("冠军模型账户、股票池或状态校验失败")
    model = load_model_artifact(version["artifact_path"], version["artifact_sha256"])
    if (str(model.get("owner_id")) != str(owner_id)
            or model.get("stock_pool_id") != pool_id
            or model.get("artifact_version") != version["model_version"]
            or model.get("horizon") != horizon_days):
        raise ModelLifecycleError("冠军模型工件身份校验失败")
    return model
