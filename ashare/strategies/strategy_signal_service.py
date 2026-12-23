"""Owner-scoped persistence for immutable-version strategy signals."""
from __future__ import annotations

from datetime import date
from uuid import uuid4

from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive


def persist_strategy_signal_run(*, owner_id: str, strategy_snapshot: dict, result) -> dict:
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("策略信号必须关联有效用户")
    if not isinstance(strategy_snapshot, dict) or not strategy_snapshot.get("id"):
        raise ValueError("策略信号缺少不可变策略定义")
    version = strategy_snapshot.get("version_number")
    digest = strategy_snapshot.get("config_sha256")
    strategy_key = strategy_snapshot.get("strategy_key")
    if (isinstance(version, bool) or not isinstance(version, int) or version <= 0
            or not isinstance(digest, str) or len(digest) != 64
            or not isinstance(strategy_key, str) or not strategy_key):
        raise ValueError("策略版本身份不完整")
    if type(result.signal_date) is not date:
        raise ValueError("策略信号日期无效")
    if result.execute_date is not None and type(result.execute_date) is not date:
        raise ValueError("策略执行日期无效")
    run_id = str(uuid4())
    signal_ids = {}
    now = now_shanghai_naive()
    with SessionLocal() as session:
        with session.begin():
            owned = session.execute(text("""
                SELECT id FROM stock_strategy_definitions
                WHERE id=:strategy_id AND owner_id=:owner_id
            """), {
                "strategy_id": strategy_snapshot["id"],
                "owner_id": owner_id,
            }).scalar_one_or_none()
            if owned is None:
                raise ValueError("策略定义不属于当前用户")
            for signal in result.signals:
                if signal.action not in {"buy", "sell", "hold"}:
                    raise ValueError("策略信号动作无效")
                if signal.signal_date != result.signal_date:
                    raise ValueError("策略信号日期与运行日期不一致")
                if signal.execute_date != result.execute_date:
                    raise ValueError("策略信号执行日期与运行日期不一致")
                signal_id = str(uuid4())
                session.execute(text("""
                    INSERT INTO paper_strategy_signals
                      (signal_id,signal_run_id,owner_id,strategy_definition_id,
                       strategy_version_number,strategy_key,config_sha256,
                       signal_date,execute_date,code,action,score,reason,
                       target_weight,created_at)
                    VALUES
                      (:signal_id,:run_id,:owner,:strategy_id,:version,:strategy_key,
                       :digest,:signal_date,:execute_date,:code,:action,:score,
                       :reason,:target_weight,:created_at)
                """), {
                    "signal_id": signal_id, "run_id": run_id, "owner": owner_id,
                    "strategy_id": strategy_snapshot["id"], "version": version,
                    "strategy_key": strategy_key, "digest": digest,
                    "signal_date": signal.signal_date,
                    "execute_date": signal.execute_date,
                    "code": signal.code, "action": signal.action,
                    "score": signal.score, "reason": signal.reason,
                    "target_weight": signal.target_weight, "created_at": now,
                })
                signal_ids[signal.code] = signal_id
    return {"signal_run_id": run_id, "signals": signal_ids}
