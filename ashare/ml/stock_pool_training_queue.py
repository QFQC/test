"""Durable MySQL worker for owner-scoped stock-pool model training tasks."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive
from ashare.ml.artifact_store import store_model_artifact
from ashare.ml.stock_pool_pipeline import train_stock_pool_model

logger = logging.getLogger(__name__)
LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 15
MAX_ATTEMPTS = 3


def _append_log(session, task_id: int, owner_id: str, event: str, message: str, now) -> None:
    session.execute(text("""
        INSERT INTO stock_pool_training_task_logs
          (task_id,owner_id,event,message,detail_json,created_at)
        VALUES (:task,:owner,:event,:message,'{}',:created)
    """), {"task": task_id, "owner": owner_id, "event": event,
          "message": message[:240], "created": now})


def _recover_expired_claims(session, now) -> int:
    rows = session.execute(text("""
        SELECT id,owner_id,attempt_count,max_attempts,cancel_requested
        FROM stock_pool_training_tasks
        WHERE status='running' AND lease_expires_at IS NOT NULL
          AND lease_expires_at < :now
        ORDER BY lease_expires_at,id
        LIMIT 20 FOR UPDATE
    """), {"now": now}).mappings().all()
    for row in rows:
        task_id, owner = int(row["id"]), str(row["owner_id"])
        cancel_requested = bool(row["cancel_requested"])
        if cancel_requested:
            session.execute(text("""
                UPDATE stock_pool_training_tasks
                SET status='cancelled',lease_token=NULL,lease_expires_at=NULL,
                    error_code='user_cancelled',finished_at=:finished
                WHERE id=:id AND status='running'
            """), {"finished": now, "id": task_id})
            _append_log(session, task_id, owner, "cancelled",
                        "Worker 租约过期时发现取消请求，任务已取消", now)
        elif int(row["attempt_count"]) < int(row["max_attempts"]):
            retry_at = now + timedelta(seconds=min(120, 15 * (2 ** max(0, int(row["attempt_count"]) - 1))))
            session.execute(text("""
                UPDATE stock_pool_training_tasks
                SET status='queued',lease_token=NULL,lease_expires_at=NULL,
                    next_retry_at=:retry,error_code='worker_lease_expired'
                WHERE id=:id AND status='running'
            """), {"retry": retry_at, "id": task_id})
            _append_log(session, task_id, owner, "requeued_after_crash",
                        "Worker 租约过期，任务已安全重新排队", now)
        else:
            session.execute(text("""
                UPDATE stock_pool_training_tasks
                SET status='failed',lease_token=NULL,lease_expires_at=NULL,
                    error_code='worker_lease_expired',finished_at=:finished
                WHERE id=:id AND status='running'
            """), {"finished": now, "id": task_id})
            _append_log(session, task_id, owner, "failed",
                        "Worker 租约过期且已达到最大尝试次数", now)
    return len(rows)


def _claim_one_task():
    now = now_shanghai_naive()
    token = uuid.uuid4().hex
    with SessionLocal() as session:
        with session.begin():
            _recover_expired_claims(session, now)
            row = session.execute(text("""
                SELECT id,owner_id,stock_pool_id,request_json,attempt_count,max_attempts
                FROM stock_pool_training_tasks
                WHERE status='queued' AND next_retry_at<=:now
                  AND attempt_count < max_attempts
                ORDER BY created_at,id
                LIMIT 1 FOR UPDATE
            """), {"now": now}).mappings().first()
            if row is None:
                return None
            task_id, owner_id = int(row["id"]), str(row["owner_id"])
            updated = session.execute(text("""
                UPDATE stock_pool_training_tasks
                SET status='running',attempt_count=attempt_count+1,
                    started_at=COALESCE(started_at,:now),heartbeat_at=:now,
                    lease_token=:token,lease_expires_at=:expires
                WHERE id=:id AND status='queued'
            """), {"now": now, "token": token,
                  "expires": now + timedelta(seconds=LEASE_SECONDS), "id": task_id})
            if updated.rowcount != 1:
                return None
            _append_log(session, task_id, owner_id, "started",
                        "Worker 已领取训练任务并开始执行", now)
            return {
                "task_id": task_id, "owner_id": owner_id,
                "stock_pool_id": row["stock_pool_id"],
                "request_json": row["request_json"], "lease_token": token,
                "attempt_count": int(row["attempt_count"]) + 1,
                "max_attempts": int(row["max_attempts"]),
            }


def _lease_heartbeat(task_id: int, token: str, stop: threading.Event) -> None:
    while not stop.wait(HEARTBEAT_SECONDS):
        now = now_shanghai_naive()
        try:
            with SessionLocal() as session:
                session.execute(text("""
                    UPDATE stock_pool_training_tasks
                    SET heartbeat_at=:now,lease_expires_at=:expires
                    WHERE id=:id AND status='running' AND lease_token=:token
                """), {"now": now, "expires": now + timedelta(seconds=LEASE_SECONDS),
                      "id": task_id, "token": token})
                session.commit()
        except Exception:
            logger.exception("stock_pool_training_worker_heartbeat_failed",
                             extra={"training_task_id": task_id})


def _finish(task_id: int, owner_id: str, token: str, status: str,
            result: dict | None = None, error_code: str | None = None) -> bool:
    now = now_shanghai_naive()
    if status not in {"succeeded", "failed", "cancelled"}:
        raise ValueError("训练任务终态无效")
    if status == "succeeded":
        digest = result.get("artifact_sha256") if isinstance(result, dict) else None
        fingerprint = result.get("pipeline_fingerprint") if isinstance(result, dict) else None
        sample_counts = result.get("sample_counts") if isinstance(result, dict) else None
        if (not isinstance(result, dict)
                or not isinstance(result.get("model_version"), str) or not result["model_version"].strip()
                or not isinstance(result.get("stock_pool_id"), str)
                or not re.fullmatch(r"[a-f0-9]{16}", result["stock_pool_id"])
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
                or not isinstance(sample_counts, dict) or not sample_counts
                or any(not isinstance(name, str) or not name.strip()
                       or isinstance(count, bool) or not isinstance(count, int) or count <= 0
                       for name, count in sample_counts.items())):
            raise ValueError("训练成功结果缺少有效模型身份、指纹、样本统计或工件摘要")
    elif result is not None or not isinstance(error_code, str) or not error_code.strip() or len(error_code) > 80:
        raise ValueError("训练失败或取消必须提供错误代码且不得保存成功结果")
    if result is not None:
        keys = ("model_version", "stock_pool_id", "horizon", "train_period",
                "validation_period", "test_period", "sample_counts",
                "validation_metrics", "test_metrics", "feature_missingness", "artifact_sha256",
                "immutable_artifact_version", "pipeline_fingerprint")
        encoded = json.dumps(
            {key: result[key] for key in keys if key in result},
            ensure_ascii=False, allow_nan=False, separators=(",", ":"),
        )
        if len(encoded.encode("utf-8")) > 256 * 1024:
            raise ValueError("训练结果快照超过 256 KiB 大小限制")
    else:
        encoded = None
    with SessionLocal() as session:
        with session.begin():
            updated = session.execute(text("""
                UPDATE stock_pool_training_tasks
                SET status=:status,result_json=:result,error_code=:error,
                    finished_at=:finished,lease_token=NULL,lease_expires_at=NULL
                WHERE id=:id AND owner_id=:owner AND status='running'
                  AND lease_token=:token AND (:status <> 'succeeded' OR cancel_requested=0)
            """), {"status": status, "result": encoded, "error": error_code,
                  "finished": now, "id": task_id, "owner": owner_id, "token": token})
            if updated.rowcount != 1:
                return False
            _append_log(session, task_id, owner_id, status,
                        "训练任务结束：" + status, now)
    return True


def _retry_or_fail(task: dict, error_code: str, retryable: bool) -> None:
    now = now_shanghai_naive()
    task_id, owner_id, token = task["task_id"], task["owner_id"], task["lease_token"]
    with SessionLocal() as session:
        with session.begin():
            row = session.execute(text("""
                SELECT cancel_requested FROM stock_pool_training_tasks
                WHERE id=:id AND owner_id=:owner AND status='running'
                  AND lease_token=:token FOR UPDATE
            """), {"id": task_id, "owner": owner_id, "token": token}).mappings().one_or_none()
            if row is None:
                return
            if bool(row["cancel_requested"]):
                session.execute(text("""
                    UPDATE stock_pool_training_tasks
                    SET status='cancelled',error_code='user_cancelled',finished_at=:finished,
                        lease_token=NULL,lease_expires_at=NULL
                    WHERE id=:id AND status='running' AND lease_token=:token
                """), {"finished": now, "id": task_id, "token": token})
                _append_log(session, task_id, owner_id, "cancelled",
                            "训练任务失败时检测到取消请求，已转为取消终态", now)
                return
            if retryable and task["attempt_count"] < task["max_attempts"]:
                delay = min(120, 15 * (2 ** (task["attempt_count"] - 1)))
                updated = session.execute(text("""
                    UPDATE stock_pool_training_tasks
                    SET status='queued',error_code=:error,next_retry_at=:retry,
                        lease_token=NULL,lease_expires_at=NULL
                    WHERE id=:id AND status='running' AND lease_token=:token
                """), {"error": error_code[:80], "retry": now + timedelta(seconds=delay),
                      "id": task_id, "token": token})
                if updated.rowcount == 1:
                    _append_log(session, task_id, owner_id, "retry_scheduled",
                                "训练失败，已按有限退避策略重新排队", now)
                return
            updated = session.execute(text("""
                UPDATE stock_pool_training_tasks
                SET status='failed',error_code=:error,finished_at=:finished,
                    lease_token=NULL,lease_expires_at=NULL
                WHERE id=:id AND status='running' AND lease_token=:token
            """), {"error": error_code[:80], "finished": now,
                  "id": task_id, "token": token})
            if updated.rowcount == 1:
                _append_log(session, task_id, owner_id, "failed",
                            "训练任务失败并达到终态", now)


def _execute_task(task: dict) -> None:
    from ashare.ml.api import (
        StockPoolModelTrainRequest, _load_bars, _load_stock_pool_task_snapshot,
        _raise_if_stock_pool_training_cancelled, _stock_pool_model_path,
    )
    from ashare.ml.stock_pool_pipeline import normalize_stock_pool, stock_pool_id
    task_id, owner_id = task["task_id"], task["owner_id"]
    try:
        request = _load_stock_pool_task_snapshot(task["request_json"])
        if not isinstance(request.get("codes"), list):
            raise ValueError("训练任务请求快照无效")
        payload = StockPoolModelTrainRequest(**request)
        codes = request["codes"]
        if not codes or any(not isinstance(code, str) for code in codes):
            raise ValueError("训练任务股票池快照无效")
        normalized_codes = normalize_stock_pool(codes)
        if normalized_codes != codes or stock_pool_id(codes, owner_id) != task["stock_pool_id"]:
            raise ValueError("训练任务股票池快照与持久化身份不一致")
        _raise_if_stock_pool_training_cancelled(task_id=task_id)
        bars = _load_bars(payload.start_date, payload.end_date, payload.source,
                          payload.adjust_type, codes)
        _raise_if_stock_pool_training_cancelled(task_id=task_id)
        if bars.empty:
            raise HTTPException(status_code=422, detail="指定范围内没有匹配的历史行情数据")
        model = train_stock_pool_model(
            bars, codes, horizon=payload.horizon,
            minimum_samples=payload.minimum_samples, owner_id=owner_id,
        )
        _raise_if_stock_pool_training_cancelled(task_id=task_id)
        model["data_source"] = payload.source
        model["adjust_type"] = payload.adjust_type
        model["requested_period"] = [payload.start_date.isoformat(), payload.end_date.isoformat()]
        immutable_path, artifact_sha, artifact_version = store_model_artifact(
            model, owner_id=owner_id, pool_id=model["stock_pool_id"],
            horizon_days=payload.horizon,
        )
        model["artifact_version"] = artifact_version
        artifact = json.dumps(model, ensure_ascii=False, allow_nan=False)
        path = _stock_pool_model_path(model["stock_pool_id"], payload.horizon)
        path.parent.mkdir(parents=True, exist_ok=True)
        import tempfile
        descriptor, temporary = tempfile.mkstemp(prefix="pool-model-", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(artifact)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        result = {
            "model_version": model["model_version"], "stock_pool": model["stock_pool"],
            "stock_pool_id": model["stock_pool_id"], "horizon": model["horizon"],
            "trained_at": model["trained_at"], "train_period": model["train_period"],
            "validation_period": model["validation_period"], "test_period": model["test_period"],
            "sample_counts": model["sample_counts"],
            "feature_missingness": model["feature_missingness"],
            "validation_metrics": model["validation_metrics"], "test_metrics": model["test_metrics"],
            "model_file": path.name, "immutable_artifact_version": artifact_version,
            "artifact_sha256": artifact_sha, "pipeline_fingerprint": model["pipeline_fingerprint"],
            "probability_note": model["probability_note"], "training_task_id": task_id,
        }
        _raise_if_stock_pool_training_cancelled(task_id=task_id)
        if not _finish(task_id, owner_id, task["lease_token"], "succeeded", result=result):
            raise RuntimeError("训练任务租约或终态已变化")
    except HTTPException as exc:
        if exc.status_code == 409:
            _finish(task_id, owner_id, task["lease_token"], "cancelled",
                    error_code="user_cancelled")
        else:
            _retry_or_fail(task, f"http_{exc.status_code}", exc.status_code >= 500 or exc.status_code == 429)
    except ValueError as exc:
        with SessionLocal() as session:
            cancelled = bool(session.execute(text("""
                SELECT cancel_requested FROM stock_pool_training_tasks
                WHERE id=:id AND owner_id=:owner AND lease_token=:token
            """), {"id": task_id, "owner": owner_id, "token": task["lease_token"]}).scalar_one_or_none())
        if cancelled:
            _finish(task_id, owner_id, task["lease_token"], "cancelled",
                    error_code="user_cancelled")
        else:
            logger.warning("stock_pool_training_task_invalid_request_or_data",
                           extra={"training_task_id": task_id, "error_type": type(exc).__name__})
            _retry_or_fail(task, type(exc).__name__, False)
    except Exception as exc:
        with SessionLocal() as session:
            cancelled = bool(session.execute(text("""
                SELECT cancel_requested FROM stock_pool_training_tasks
                WHERE id=:id AND owner_id=:owner AND lease_token=:token
            """), {"id": task_id, "owner": owner_id, "token": task["lease_token"]}).scalar_one_or_none())
        if cancelled:
            _finish(task_id, owner_id, task["lease_token"], "cancelled",
                    error_code="user_cancelled")
        else:
            logger.exception("stock_pool_training_worker_execution_failed",
                             extra={"training_task_id": task_id, "attempt": task["attempt_count"]})
            _retry_or_fail(task, type(exc).__name__, True)


def process_one_stock_pool_training_task() -> dict:
    task = _claim_one_task()
    if task is None:
        return {"status": "idle"}
    stop = threading.Event()
    heartbeat = threading.Thread(
        target=_lease_heartbeat, args=(task["task_id"], task["lease_token"], stop),
        name=f"stock-pool-training-lease-{task['task_id']}", daemon=True,
    )
    heartbeat.start()
    try:
        _execute_task(task)
    finally:
        stop.set()
        heartbeat.join(timeout=2)
    return {"status": "processed", "task_id": task["task_id"],
            "attempt": task["attempt_count"]}
