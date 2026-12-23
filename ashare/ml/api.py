"""Minimal HTTP endpoints for technical indicators and ML stock ranking."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import unicodedata
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Literal

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, text

from ashare.analysis.indicator_service import calculate_indicators, list_indicators
from ashare.database import DailyBar, DataQuality, SessionLocal, Stock, TradeCalendar, engine, now_shanghai_naive
from ashare.config import PROJECT_ROOT
from ashare.ml.probability_model import (
    feature_catalog, predict_candidates, train_probability_model,
)
from ashare.ml.stock_pool_pipeline import (
    normalize_stock_pool, recommend_stock_pool, stock_pool_id, train_stock_pool_model,
    rolling_training_history, stock_pool_pipeline_fingerprint,
)
from ashare.ml.artifact_store import store_model_artifact
from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.model_lifecycle_runtime import load_champion_model


def _load_stock_pool_task_snapshot(raw: str) -> dict:
    """Decode persisted task JSON without accepting duplicate keys or non-finite numbers."""
    def reject_duplicate_keys(pairs):
        decoded = {}
        for key, value in pairs:
            if key in decoded:
                raise ValueError("训练任务快照包含重复 JSON 键")
            decoded[key] = value
        return decoded

    def reject_non_finite(value):
        raise ValueError("训练任务快照包含非有限 JSON 数值")

    try:
        value = json.loads(
            raw,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_non_finite,
        )
    except (json.JSONDecodeError, RecursionError, TypeError, UnicodeError) as exc:
        raise ValueError("训练任务快照 JSON 损坏或无法解码") from exc
    if not isinstance(value, dict):
        raise ValueError("训练任务快照必须为 JSON 对象")
    return value


def _record_stock_pool_prediction_monitor_event(*, owner_id: str, pool_id: str, horizon: int,
                                               model_version: str, status: str,
                                               feature_missingness: dict | None = None,
                                               input_drift: dict | None = None,
                                               prediction_distribution: dict | None = None,
                                               error_code: str | None = None) -> None:
    if status not in {"succeeded", "failed"} or not re.fullmatch(r"[a-f0-9]{16}", pool_id):
        raise ValueError("预测监控事件身份无效")
    if not isinstance(model_version, str) or not model_version.strip() or len(model_version) > 120:
        raise ValueError("预测监控模型版本无效")
    payloads = [feature_missingness or {}, input_drift or {}, prediction_distribution or {}]
    encoded = [json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) for value in payloads]
    if any(len(value.encode("utf-8")) > 32768 for value in encoded):
        raise ValueError("预测监控快照超过大小限制")
    with SessionLocal() as session:
        session.execute(text("""
            INSERT INTO ml_stock_pool_prediction_monitor_events
              (owner_id,pool_id,horizon_days,model_version,status,error_code,
               feature_missingness_json,input_drift_json,prediction_distribution_json,created_at)
            VALUES (:owner,:pool,:horizon,:version,:status,:error,:missing,:drift,:prediction,:created)
        """), {"owner":str(owner_id),"pool":pool_id,"horizon":horizon,"version":model_version,
              "status":status,"error":error_code,"missing":encoded[0],"drift":encoded[1],
              "prediction":encoded[2],"created":now_shanghai_naive()})
        session.commit()


def _safe_record_stock_pool_prediction_monitor_event(**kwargs) -> None:
    try:
        _record_stock_pool_prediction_monitor_event(**kwargs)
    except Exception:
        logging.getLogger(__name__).exception(
            "stock_pool_prediction_monitor_persist_failed",
            extra={"pool_id": kwargs.get("pool_id"), "status": kwargs.get("status")},
        )


def _safe_record_stock_pool_prediction_monitor_event(**kwargs) -> None:
    try:
        _record_stock_pool_prediction_monitor_event(**kwargs)
    except Exception:
        logging.getLogger(__name__).exception(
            "stock_pool_prediction_monitor_persist_failed",
            extra={"pool_id": kwargs.get("pool_id"), "status": kwargs.get("status")},
        )


def _append_stock_pool_training_task_log(*, task_id: int, owner_id: str, event: str, message: str) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", event) or not isinstance(message, str) or not message.strip() or len(message) > 240:
        raise ValueError("训练任务日志字段无效")
    with SessionLocal() as session:
        session.execute(text("""
            INSERT INTO stock_pool_training_task_logs (task_id,owner_id,event,message,detail_json,created_at)
            SELECT id,:owner,:event,:message,'{}',:created
            FROM stock_pool_training_tasks WHERE id=:id AND owner_id=:owner
        """), {"id":task_id,"owner":str(owner_id),"event":event,"message":message,"created":now_shanghai_naive()})
        session.commit()


def _create_stock_pool_training_task(*, owner_id: str, payload, codes: list[str]) -> int:
    request = {
        "codes": list(codes), "watchlist_id": payload.watchlist_id,
        "start_date": payload.start_date.isoformat(), "end_date": payload.end_date.isoformat(),
        "horizon": payload.horizon, "source": payload.source,
        "adjust_type": payload.adjust_type, "minimum_samples": payload.minimum_samples,
    }
    now = now_shanghai_naive()
    with SessionLocal() as session:
        with session.begin():
            inserted = session.execute(text("""
                INSERT INTO stock_pool_training_tasks
                  (owner_id,status,source,adjust_type,start_date,end_date,horizon,
                   stock_pool_id,request_json,created_at,started_at,heartbeat_at)
                VALUES (:owner,'running',:source,:adjust,:start,:end,:horizon,
                        :pool,:request,:created,:started,:heartbeat)
            """), {
                "owner": str(owner_id), "source": payload.source, "adjust": payload.adjust_type,
                "start": payload.start_date, "end": payload.end_date, "horizon": payload.horizon,
                "pool": stock_pool_id(codes, owner_id),
                "request": json.dumps(request, ensure_ascii=False, separators=(",", ":")),
                "created": now, "started": now, "heartbeat": now,
            })
            task_id = inserted.lastrowid
            if task_id is None:
                raise RuntimeError("训练任务登记未返回主键")
    _append_stock_pool_training_task_log(task_id=int(task_id), owner_id=str(owner_id), event="started", message="训练任务已开始执行")
    return int(task_id)


def _finish_stock_pool_training_task(*, task_id: int, status: str,
                                     result: dict | None = None,
                                     error_code: str | None = None) -> None:
    if (isinstance(task_id, bool) or not isinstance(task_id, int)
            or not 1 <= task_id <= 2**63 - 1):
        raise ValueError("训练任务 ID 超出数据库整数范围")
    if not isinstance(status, str) or status not in {"succeeded", "failed", "cancelled"}:
        raise ValueError("训练任务终态无效")
    if status == "succeeded" and not isinstance(result, dict):
        raise ValueError("训练成功必须持久化结果快照")
    if status == "succeeded":
        model_version = result.get("model_version")
        pool_id = result.get("stock_pool_id")
        artifact_digest = result.get("artifact_sha256")
        if (
            not isinstance(model_version, str) or not model_version.strip()
            or len(model_version) > 160
            or any(unicodedata.category(char) == "Cc" for char in model_version)
            or not isinstance(pool_id, str) or not re.fullmatch(r"[a-f0-9]{16}", pool_id)
            or not isinstance(artifact_digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", artifact_digest)
            or not isinstance(result.get("sample_counts"), dict)
            or not result.get("sample_counts")
            or any(
                not isinstance(name, str) or not name.strip()
                or isinstance(count, bool) or not isinstance(count, int)
                or count <= 0 or count > 2**63 - 1
                for name, count in result.get("sample_counts", {}).items()
            )
        ):
            raise ValueError("训练成功结果缺少有效模型身份、样本统计或工件摘要")
    if status in {"failed", "cancelled"} and result is not None:
        raise ValueError("训练失败不得持久化成功结果快照")
    if status in {"failed", "cancelled"} and (
        not isinstance(error_code, str) or not error_code.strip()
        or len(error_code) > 80
    ):
        raise ValueError("训练失败必须提供有效错误代码")
    if status == "succeeded" and error_code is not None:
        raise ValueError("训练成功不得携带失败错误代码")
    result_json = None
    if result is not None:
        keys = ("model_version", "stock_pool_id", "horizon", "train_period",
                "validation_period", "test_period", "sample_counts",
                "validation_metrics", "test_metrics", "artifact_sha256",
                "immutable_artifact_version", "pipeline_fingerprint")
        try:
            result_json = json.dumps(
                {key: result[key] for key in keys if key in result},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            encoded_result = result_json.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("训练结果快照包含无效 Unicode 字符") from exc
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("训练结果快照包含不可序列化或非有限数值") from exc
        if len(encoded_result) > 256 * 1024:
            raise ValueError("训练结果快照超过 256 KiB 大小限制")
    with SessionLocal() as session:
        with session.begin():
            updated = session.execute(text("""
                UPDATE stock_pool_training_tasks
                SET status=:status,result_json=:result,error_code=:error,finished_at=:finished
                WHERE id=:id AND status='running' AND (:status <> 'succeeded' OR cancel_requested=0)
            """), {"status": status, "result": result_json, "error": error_code,
                  "finished": now_shanghai_naive(), "id": task_id})
            if updated.rowcount != 1:
                raise RuntimeError("训练任务状态已变化或任务不存在")
            owner_id = session.execute(
                text("SELECT owner_id FROM stock_pool_training_tasks WHERE id=:id"),
                {"id": task_id},
            ).scalar_one()
            session.execute(text("""
                INSERT INTO stock_pool_training_task_logs
                  (task_id,owner_id,event,message,detail_json,created_at)
                VALUES (:id,:owner,:event,:message,'{}',:created)
            """), {"id": task_id, "owner": str(owner_id), "event": status,
                  "message": "训练任务结束：" + status, "created": now_shanghai_naive()})

def _record_stock_pool_training_failure(task_id: int, error_code: str) -> None:
    """Best-effort failure audit that never masks the original training exception."""
    try:
        _finish_stock_pool_training_task(
            task_id=task_id, status="failed", error_code=error_code,
        )
    except Exception:
        logging.getLogger(__name__).exception(
            "stock_pool_training_task_failure_record_failed",
            extra={"training_task_id": task_id, "error_code": error_code},
        )


def _stock_pool_training_cancel_requested(*, task_id: int) -> bool:
    with SessionLocal() as session:
        return bool(session.execute(text("""
            SELECT cancel_requested FROM stock_pool_training_tasks WHERE id=:id
        """), {"id": task_id}).scalar_one_or_none())


def _raise_if_stock_pool_training_cancelled(*, task_id: int) -> None:
    if _stock_pool_training_cancel_requested(task_id=task_id):
        raise HTTPException(status_code=409, detail="训练任务已按用户请求取消")


def _heartbeat_stock_pool_training_task(*, task_id: int) -> bool:
    """Refresh liveness evidence for a running synchronous training request."""
    if (isinstance(task_id, bool) or not isinstance(task_id, int)
            or not 1 <= task_id <= 2**63 - 1):
        raise ValueError("训练任务 ID 超出数据库整数范围")
    now = now_shanghai_naive()
    with SessionLocal() as session:
        with session.begin():
            updated = session.execute(text("""
                UPDATE stock_pool_training_tasks
                SET heartbeat_at=:heartbeat
                WHERE id=:id AND status='running'
            """), {"heartbeat": now, "id": task_id})
            return updated.rowcount == 1


def _stock_pool_training_task_is_stale(*, status: str, heartbeat_at: datetime | None, now: datetime | None = None) -> bool:
    """Flag old liveness evidence without mutating the task's persisted state."""
    if status != "running":
        return False
    if heartbeat_at is None:
        return True
    current = now or now_shanghai_naive()
    if not isinstance(heartbeat_at, datetime) or not isinstance(current, datetime):
        return True
    # Mixing aware and naive timestamps makes elapsed-time evidence ambiguous.
    if (heartbeat_at.tzinfo is None) != (current.tzinfo is None):
        return True
    age_seconds = (current - heartbeat_at).total_seconds()
    # A timestamp materially ahead of the API clock is invalid liveness evidence.
    return age_seconds > 90 or age_seconds < -30


def _run_stock_pool_training_heartbeat(*, task_id: int, stop_event: threading.Event,
                                       interval_seconds: int = 15) -> None:
    """Emit real worker liveness while the request is executing; never invent progress."""
    while not stop_event.wait(interval_seconds):
        try:
            if not _heartbeat_stock_pool_training_task(task_id=task_id):
                return
        except Exception:
            # A transient database failure appears as an aging heartbeat to readers.
            # Do not interrupt training or turn a DB outage into a false task result.
            continue

_MODEL_TRAIN_LOCK = threading.Lock()
_MODEL_OPTIMIZE_LOCK = threading.Lock()


class ModelTrainRequest(BaseModel):
    model_config = {"extra": "forbid"}
    start_date: date = date(2020, 1, 1)
    end_date: date = date.today()
    horizon: int = Field(default=5, ge=1, le=60)
    source: str = Field(default="baostock", min_length=1, max_length=30)
    adjust_type: str = Field(default="qfq", pattern="^(qfq|hfq|none)$")


class StockPoolModelTrainRequest(BaseModel):
    model_config = {"extra": "forbid"}
    codes: list[str] | None = Field(default=None, min_length=1, max_length=100)
    watchlist_id: int | None = Field(default=None, ge=1)
    start_date: date = date(2020, 1, 1)
    end_date: date = date.today()
    horizon: int = Field(default=5, ge=1, le=60)
    source: str = Field(default="baostock", min_length=1, max_length=30)
    adjust_type: str = Field(default="qfq", pattern="^(qfq|hfq|none)$")
    minimum_samples: int = Field(default=1000, ge=100, le=2_000_000)


class StockPoolRolloutAccountRequest(BaseModel):
    model_config = {"extra": "forbid"}
    pool_id: str = Field(min_length=16, max_length=16)
    horizon: int = Field(default=5, ge=1, le=60)
    account_id: str = Field(min_length=1, max_length=36)


class StockPoolModelOptimizeRequest(BaseModel):
    model_config = {"extra": "forbid"}
    pool_id: str = Field(min_length=16, max_length=16)
    horizon: int = Field(default=5, ge=1, le=60)
    start_date: date
    end_date: date
    initial_cash: float = Field(default=1_000_000, gt=0, le=1_000_000_000_000)
    objective: Literal["sharpe_ratio", "win_rate", "profit_loss_ratio", "total_return"] = "sharpe_ratio"
    parameter_space: dict[str, list[Any]] = Field(default_factory=lambda: {
        "min_probability": [0.50, 0.55, 0.60],
        "top_n": [5, 10],
    }, min_length=1, max_length=2)
    max_combinations: int = Field(default=12, ge=1, le=30)
    min_closed_trades: int = Field(default=30, ge=0, le=10000)
    train_window_days: int = Field(default=504, ge=30, le=3650)
    test_window_days: int = Field(default=63, ge=5, le=1000)
    step_days: int = Field(default=63, ge=5, le=1000)

    def validated_parameter_space(self) -> dict[str, list[Any]]:
        allowed = {"min_probability", "top_n"}
        normalized: dict[str, list[Any]] = {}
        for name, values in self.parameter_space.items():
            if name not in allowed or not isinstance(values, list) or not values:
                raise ValueError("仅允许优化 min_probability 和 top_n，且候选值不能为空")
            if len(values) > 10:
                raise ValueError("单个参数最多 10 个候选值")
            if name == "min_probability":
                if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1 for v in values):
                    raise ValueError("min_probability 候选值必须在 0 到 1 之间")
            if name == "top_n":
                if any(isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 100 for v in values):
                    raise ValueError("top_n 候选值必须为 1–100 的整数")
            normalized[name] = values
        combinations = 1
        for values in normalized.values():
            combinations *= len(values)
        if combinations > self.max_combinations:
            raise ValueError("参数组合数量超过 max_combinations")
        if self.step_days < self.test_window_days:
            raise ValueError("step_days 不得小于 test_window_days")
        available_days = (self.end_date - self.start_date).days + 1
        if available_days < self.train_window_days + self.test_window_days:
            raise ValueError("日期范围不足以形成 walk-forward 训练和测试窗口")
        folds = 1 + (available_days - self.train_window_days - self.test_window_days) // self.step_days
        if folds > 12 or folds * self.max_combinations > 200:
            raise ValueError("walk-forward 规模超过资源上限，请缩短日期范围或减少参数组合")
        return normalized


def _stock_pool_model_path(pool_id: str, horizon: int) -> Path:
    if not re.fullmatch(r"[a-f0-9]{16}", pool_id):
        raise HTTPException(status_code=422, detail="股票池模型标识无效")
    return _model_path(horizon).parent / f"probability_pool_{pool_id}_{horizon}d.json"


def _model_path(horizon: int | None = None) -> Path:
    configured = os.getenv("STOCK1_MODEL_DIR", "").strip()
    if configured:
        root = Path(configured).expanduser()
        if not root.is_absolute():
            root = PROJECT_ROOT / root
    elif engine.dialect.name == "sqlite":
        database_path = engine.url.database or "data/ashare.db"
        root = Path(database_path).expanduser().resolve().parent / "models"
    else:
        root = PROJECT_ROOT / "data" / "models"
    filename = "probability_latest.json" if horizon is None else f"probability_{horizon}d.json"
    return root / filename


def _read_model(horizon: int | None = None) -> dict:
    path = _model_path(horizon)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="尚未训练模型，请先提交训练任务")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="模型文件无法读取") from exc


def _load_bars(
    start_date: date,
    end_date: date,
    source: str,
    adjust_type: str,
    codes: list[str] | None = None,
) -> pd.DataFrame:
    """Use the exact quality/PIT data loader shared with walk-forward backtests."""
    from ashare.backtest.data_loader import load_backtest_data

    return load_backtest_data(
        start_date, end_date, codes=codes, source=source,
        adjust_type=adjust_type, include_fundamentals=codes is not None,
    )

def _load_recent_verified_stock_pool_bars(codes, source: str, adjust_type: str):
    """Load the same quality-approved rolling window used by walk-forward refits."""
    today = now_shanghai_naive().date()
    bars = _load_bars(
        today - timedelta(days=247), today, source, adjust_type, list(codes),
    )
    if bars.empty:
        raise ValueError("股票池没有质量审核通过的滚动行情数据")
    latest_date = pd.to_datetime(bars["trade_date"], errors="coerce").max().date()
    history = rolling_training_history(bars, latest_date)
    if history.empty:
        raise ValueError("当前行情不足完整的 240 日滚动训练窗口")
    return history, latest_date



def _normalize_stock_code(value: str) -> str:
    from ashare.data.stock_service import normalize_stock_code

    code = value.strip().lower() if isinstance(value, str) else value
    if isinstance(code, str) and len(code) == 6 and code.isdigit():
        prefix = "bj" if code[0] in "48" or code.startswith("92") else "sh" if code[0] in "56" else "sz" if code[0] in "0123" else ""
        if prefix:
            code = prefix + code
    return normalize_stock_code(code)


INDICATOR_PARAMETER_CONTRACT = {
    "ma": {"periods": [5, 10, 20, 60], "formula": "rolling arithmetic mean; min_periods=period"},
    "ema": {"periods": [5, 10, 20, 60], "formula": "exponential weighted mean; span=period; adjust=False"},
    "macd": {"fast": 12, "slow": 26, "signal": 9, "formula": "DIF=EMA(fast)-EMA(slow); DEA=EMA(DIF,signal); histogram=2*(DIF-DEA)"},
    "rsi": {"periods": [6, 12, 24], "formula": "Wilder smoothing; flat series=50; gain-only=100"},
    "cci": {"period": 20, "constant": 0.015, "formula": "typical price deviation divided by constant times mean absolute deviation"},
    "kdj": {"period": 9, "k_period": 3, "d_period": 3, "formula": "rolling RSV; K/D use recursive 1/3 smoothing; J=3K-2D"},
    "bollinger": {"period": 20, "num_std": 2.0, "std_ddof": 0, "formula": "rolling mean +/- num_std population standard deviations"},
    "atr": {"period": 14, "formula": "true range with Wilder smoothing"},
    "volume": {"periods": [5, 10, 20], "formula": "rolling arithmetic mean; min_periods=period"},
    "volume_ratio": {"period": 5, "formula": "current volume / rolling average including current bar"},
    "obv": {"formula": "cumulative volume signed by close-to-close direction"},
}
INDICATOR_OUTPUT_UNITS = {
    "ma_*": "CNY/share",
    "ema_*": "CNY/share",
    "macd_dif/macd_dea/macd": "CNY/share",
    "rsi_*": "index points (0-100)",
    "cci_*": "index points",
    "kdj_rsv/kdj_k/kdj_d/kdj_j": "index points",
    "boll_upper/boll_middle/boll_lower": "CNY/share",
    "boll_width/boll_percent_b": "ratio",
    "atr": "CNY/share",
    "volume_ma_*": "shares",
    "volume_ratio_*": "ratio",
    "obv": "cumulative shares",
}

def build_router(
    require_api_key: Callable,
    require_user_or_api_key: Callable | None = None,
    current_user: Callable | None = None,
):
    # Browser sessions and legacy API-key clients share the same protected analysis API.
    auth_dependency = require_user_or_api_key or require_api_key
    current_user_dependency = current_user or auth_dependency
    router = APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(auth_dependency)],
        tags=["stock-analysis"],
    )

    @router.get("/indicators")
    def indicators_catalog():
        guide = [
            {"name": "ma", "label": "简单移动平均线", "default_periods": [5, 10, 20, 60], "meaning": "平滑价格观察趋势；短期均线上穿长期均线可作为趋势增强线索。"},
            {"name": "ema", "label": "指数移动平均线", "default_periods": [5, 10, 20, 60], "meaning": "对近期价格赋予更高权重，响应快于同周期 MA。"},
            {"name": "macd", "label": "指数平滑异同移动平均线", "default_periods": [12, 26, 9], "meaning": "DIF、DEA 与柱体观察趋势和动能变化。"},
            {"name": "rsi", "label": "相对强弱指标", "default_periods": [6, 12, 24], "meaning": "常用 70/30 作为偏强/偏弱参考区间，不是独立买卖信号。"},
            {"name": "cci", "label": "商品通道指数", "default_periods": [20], "meaning": "常用 +100/-100 观察价格偏离程度。"},
            {"name": "kdj", "label": "随机指标", "default_periods": [9, 3, 3], "meaning": "K、D、J 观察短期动量和区间位置。"},
            {"name": "bollinger", "label": "布林带", "default_periods": [20, 2], "meaning": "中轨为均线，上下轨为波动区间参考。"},
            {"name": "atr", "label": "平均真实波幅", "default_periods": [14], "meaning": "衡量价格波动幅度，不判断涨跌方向。"},
            {"name": "volume", "label": "成交量均线", "default_periods": [5, 10, 20], "meaning": "比较当前成交量与不同周期均量。"},
            {"name": "volume_ratio", "label": "量比（简化历史口径）", "default_periods": [5], "meaning": "当前成交量与最近 5 个交易日均量的比值。"},
            {"name": "obv", "label": "能量潮", "default_periods": [], "meaning": "按涨跌方向累积成交量，观察量价趋势。"},
        ]
        for item in guide:
            item["parameters"] = INDICATOR_PARAMETER_CONTRACT.get(item["name"], {})
        return {"items": list_indicators(), "guide": guide}

    @router.get("/stocks/{code}/indicators")
    def stock_indicators(
        code: str,
        source: str = Query(default="baostock", min_length=1, max_length=30),
        adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
        limit: int = Query(default=250, ge=60, le=1000),
    ):
        try:
            code = _normalize_stock_code(code)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        session = SessionLocal()
        try:
            passed_quality = session.query(DataQuality.id).filter(
                DataQuality.code == DailyBar.code,
                DataQuality.trade_date == DailyBar.trade_date,
                DataQuality.source == DailyBar.source,
                DataQuality.adjust_type == DailyBar.adjust_type,
                DataQuality.quality_status == "passed",
            ).exists()
            non_passing_quality = session.query(DataQuality.id).filter(
                DataQuality.code == DailyBar.code,
                DataQuality.trade_date == DailyBar.trade_date,
                DataQuality.source == DailyBar.source,
                DataQuality.adjust_type == DailyBar.adjust_type,
                DataQuality.quality_status != "passed",
            ).exists()
            rows = session.execute(
                select(
                    DailyBar.code, DailyBar.trade_date, DailyBar.open, DailyBar.high,
                    DailyBar.low, DailyBar.close, DailyBar.volume, DailyBar.amount,
                    DailyBar.turn, DailyBar.pct_chg, DailyBar.pe_ttm, DailyBar.pb_mrq,
                    DailyBar.ps_ttm, DailyBar.pcf_ncf_ttm, DailyBar.is_st,
                    DailyBar.source, DailyBar.adjust_type, DailyBar.collected_at,
                    DailyBar.quality_status,
                )
                .where(
                    DailyBar.code == code,
                    DailyBar.source == source,
                    DailyBar.adjust_type == adjust_type,
                    or_(DailyBar.tradestatus.is_(None), DailyBar.tradestatus != 0),
                    passed_quality,
                    ~non_passing_quality,
                )
                .order_by(DailyBar.trade_date.desc())
                .limit(limit)
            ).mappings().all()
            today = now_shanghai_naive().date()
            calendar_today = session.query(TradeCalendar).filter(
                TradeCalendar.market == "CN",
                TradeCalendar.trade_date == today,
            ).one_or_none()
            expected_latest_trade_date = session.query(TradeCalendar.trade_date).filter(
                TradeCalendar.market == "CN",
                TradeCalendar.is_open == 1,
                TradeCalendar.trade_date <= today,
            ).order_by(TradeCalendar.trade_date.desc()).limit(1).scalar()
        finally:
            session.close()
        if not rows:
            raise HTTPException(
                status_code=404,
                detail="没有找到该股票质量审计明确通过的行情数据；不会使用未核验行情计算指标",
            )
        frame = pd.DataFrame([dict(row) for row in reversed(rows)])
        try:
            calculated = calculate_indicators(frame)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        latest = calculated.iloc[-1].to_dict()
        latest_trade_date = pd.to_datetime(latest["trade_date"]).date()
        if calendar_today is None or expected_latest_trade_date is None:
            freshness_status = "unknown"
        elif latest_trade_date == expected_latest_trade_date:
            freshness_status = "current"
        elif latest_trade_date < expected_latest_trade_date:
            freshness_status = "stale"
        else:
            freshness_status = "calendar_conflict"
        source_units = {
            "price": "CNY/share",
            "volume": "shares",
            "amount": "CNY",
            "turnover": "%",
            "pct_chg": "%",
            "valuation_multiples": "multiple (x)",
        } if source == "baostock" else {
            "price": None, "volume": None, "amount": None,
            "turnover": None, "pct_chg": None, "valuation_multiples": None,
        }
        adjustment_semantics = {
            "qfq": "前复权（BaoStock adjustflag=2）",
            "hfq": "后复权（BaoStock adjustflag=1）",
            "none": "不复权（BaoStock adjustflag=3）",
        }[adjust_type] if source == "baostock" else {
            "qfq": "前复权；供应商标志映射未独立核实",
            "hfq": "后复权；供应商标志映射未独立核实",
            "none": "不复权；供应商标志映射未独立核实",
        }[adjust_type]
        metadata_fields = {
            "code", "trade_date", "source", "adjust_type", "quality_status",
            "open", "high", "low", "close", "volume", "amount", "turn", "pct_chg",
            "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st", "collected_at",
        }
        return {
            "code": code,
            "trade_date": str(latest["trade_date"]),
            "source": source,
            "adjust_type": adjust_type,
            "quality_status": "passed",
            "field_units": source_units,
            "adjustment_semantics": adjustment_semantics,
            "freshness": {
                "status": freshness_status,
                "latest_persisted_trade_date": latest_trade_date.isoformat(),
                "expected_latest_trade_date": (
                    expected_latest_trade_date.isoformat()
                    if expected_latest_trade_date is not None else None
                ),
                "calendar_record_date": (
                    calendar_today.trade_date.isoformat() if calendar_today else None
                ),
                "calendar_source": calendar_today.source if calendar_today else None,
                "calendar_updated_at": (
                    calendar_today.updated_at.isoformat()
                    if calendar_today and calendar_today.updated_at else None
                ),
                "note": "仅在交易日历存在当日记录时比较最新质量通过行情；缺少当日交易日历时新鲜度为 unknown，不按自然日猜测。",
            },
            "indicator_parameters": INDICATOR_PARAMETER_CONTRACT,
            "indicator_output_units": INDICATOR_OUTPUT_UNITS,
            "collected_at": (
                latest["collected_at"].isoformat()
                if latest.get("collected_at") is not None else None
            ),
            "history_start_date": str(calculated.iloc[0]["trade_date"]),
            "history_end_date": str(calculated.iloc[-1]["trade_date"]),
            "history_rows": int(len(calculated)),
            "market_snapshot": {
                key: (
                    None if pd.isna(latest.get(key))
                    else latest.get(key).item() if hasattr(latest.get(key), "item")
                    else latest.get(key)
                )
                for key in (
                    "close", "pct_chg", "volume", "amount", "turn",
                    "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st",
                )
            },
            "indicators": {
                key: (None if pd.isna(value) else float(value))
                for key, value in latest.items()
                if key not in metadata_fields and isinstance(value, (int, float))
            },
            "history": calculated.tail(120).replace({float("nan"): None}).to_dict(orient="records"),
        }

    @router.post("/models/train")
    def train_model(payload: ModelTrainRequest):
        if not _MODEL_TRAIN_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=503, detail="模型训练任务正在执行，请稍后重试", headers={"Retry-After": "10"})
        try:
            return _train_model_locked(payload)
        finally:
            _MODEL_TRAIN_LOCK.release()

    def _train_model_locked(payload: ModelTrainRequest):
        if payload.start_date >= payload.end_date:
            raise HTTPException(status_code=422, detail="开始日期必须早于结束日期")
        bars = _load_bars(payload.start_date, payload.end_date, payload.source, payload.adjust_type)
        if bars.empty:
            raise HTTPException(status_code=422, detail="指定范围内没有匹配的历史行情数据")
        try:
            model = train_probability_model(bars, horizon=payload.horizon)
            _raise_if_stock_pool_training_cancelled(task_id=task_id)
            model["data_source"] = payload.source
            model["adjust_type"] = payload.adjust_type
            model["requested_period"] = [payload.start_date.isoformat(), payload.end_date.isoformat()]
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        artifact = json.dumps(model, ensure_ascii=False, allow_nan=False)
        paths = (_model_path(payload.horizon), _model_path())
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix="probability-", suffix=".tmp", dir=path.parent)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(artifact)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return {
            "model_version": model["model_version"],
            "algorithm": model["algorithm"],
            "target": model["target"],
            "trained_at": model["trained_at"],
            "train_period": model["train_period"],
            "validation_period": model["validation_period"],
            "test_period": model["test_period"],
            "sample_counts": model["sample_counts"],
            "validation_metrics": model["validation_metrics"],
            "test_metrics": model["test_metrics"],
            "calibration": model.get("calibration", {"method": "none"}),
            "calibration_period": model.get("calibration_period"),
            "probability_note": model.get("probability_note", "模型概率为研究估计，不构成收益保证。"),
            "model_file": path.name,
        }

    @router.get("/models/latest")
    def latest_model(horizon: int | None = Query(default=None, ge=1, le=60)):
        model = _read_model(horizon)
        return {
            key: model.get(key)
            for key in (
                "model_version", "algorithm", "target", "horizon", "features", "data_source", "adjust_type", "requested_period",
                "trained_at", "train_period", "validation_period", "test_period",
                "sample_counts", "validation_metrics", "test_metrics", "calibration", "calibration_period", "probability_note",
            )
        }

    @router.get("/predictions")
    def stock_predictions(
        limit: int = Query(default=50, ge=1, le=500),
        horizon: int | None = Query(default=None, ge=1, le=60),
        min_probability: float = Query(default=0.0, ge=0.0, le=1.0),
        risk_level: str | None = Query(default=None, pattern="^(高|中|相对较低)$"),
        market: str | None = Query(default=None, pattern="^(sh|sz|bj)$"),
        industry: str | None = Query(default=None, min_length=1, max_length=80),
    ):
        model = _read_model(horizon)
        source = model.get("data_source", "baostock")
        adjust_type = model.get("adjust_type", "qfq")
        session = SessionLocal()
        try:
            latest_date = session.query(DailyBar.trade_date).filter(
                DailyBar.source == source, DailyBar.adjust_type == adjust_type
            ).order_by(DailyBar.trade_date.desc()).limit(1).scalar()
        finally:
            session.close()
        if latest_date is None:
            raise HTTPException(status_code=422, detail="数据库中没有可用于预测的行情日期")
        bars = _load_bars(latest_date - timedelta(days=240), latest_date, source, adjust_type)
        if bars.empty:
            raise HTTPException(status_code=422, detail="近期行情数据不足，无法生成预测")
        try:
            candidates = predict_candidates(bars, model, limit=500)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        session = SessionLocal()
        try:
            codes = [item["code"] for item in candidates]
            stocks = session.query(Stock).filter(Stock.code.in_(codes)).all() if codes else []
            metadata = {
                row.code: {"name": row.name, "market": row.market, "industry": row.industry}
                for row in stocks
            }
        finally:
            session.close()
        filtered = []
        for item in candidates:
            stock = metadata.get(item["code"], {})
            item["name"] = stock.get("name", "")
            item["market"] = stock.get("market", "")
            item["industry"] = stock.get("industry", "")
            if item.get("up_probability", 0.0) < min_probability:
                continue
            if risk_level and item.get("risk_level") != risk_level:
                continue
            if market and item["market"] != market:
                continue
            if industry and industry.casefold() not in item["industry"].casefold():
                continue
            filtered.append(item)
        return {
            "model_version": model["model_version"],
            "artifact_version": model.get("artifact_version"),
            "inference_trained_through": latest_date.isoformat(),
            "training_policy": serving_model["training_policy"],
            "deployment_params": deployment or None,
            "target": model["target"],
            "items": filtered[:limit],
            "filters": {
                "min_probability": min_probability,
                "risk_level": risk_level,
                "market": market,
                "industry": industry,
            },
            "note": model.get("probability_note", "模型概率为研究估计，不构成收益保证。"),
        }

    @router.get("/stocks/{code}/fundamentals")
    def stock_fundamentals(
        code: str,
        as_of: date | None = Query(default=None),
    ):
        from ashare.data.tushare_fundamental_provider import get_fundamental_snapshot
        try:
            normalized = _normalize_stock_code(code)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        today = now_shanghai_naive().date()
        cutoff = as_of or today
        if cutoff > today:
            raise HTTPException(status_code=422, detail="财务 PIT 查询日期不能晚于当前日期")
        snapshot = get_fundamental_snapshot(normalized, cutoff)
        field_units = None
        field_unit_note = "财务金额字段单位未由当前来源契约明确证明；保持供应商原值，不做单位换算。"
        if snapshot:
            field_units = {
                "roe": "%" if snapshot["source"] == "baostock_financial" else "供应商原始数值尺度，未统一",
                "debt_to_assets": "%" if snapshot["source"] == "baostock_financial" else "供应商原始数值尺度，未统一",
                "revenue_growth": "%" if snapshot["source"] == "baostock_financial" else "供应商原始数值尺度，未统一",
                "profit_growth": "%" if snapshot["source"] == "baostock_financial" else "供应商原始数值尺度，未统一",
                "gross_margin": "%" if snapshot["source"] == "baostock_financial" else "供应商原始数值尺度，未统一",
                "current_ratio": "无量纲比率",
                "quick_ratio": "无量纲比率",
                "operating_cashflow_to_revenue": "比率值；数值尺度未统一",
                "eps": "元/股",
                "bps": "元/股" if snapshot["source"] == "tushare_fina_indicator" else "未提供",
                "total_revenue": "金额单位未核实",
                "net_profit_parent": "金额单位未核实",
                "total_assets": "金额单位未核实" if snapshot["source"] == "tushare_fina_indicator" else "未提供",
                "total_liabilities": "金额单位未核实" if snapshot["source"] == "tushare_fina_indicator" else "未提供",
            }
        return {
            "code": normalized,
            "as_of_date": cutoff.isoformat(),
            "availability_rule": "announcement_date_strictly_before_as_of_date",
            "availability_granularity": "date_only",
            "available": snapshot is not None,
            "source": snapshot["source"] if snapshot else None,
            "field_units": field_units,
            "field_unit_note": field_unit_note,
            "items": snapshot,
            "note": "仅使用公告日期严格早于查询日期的财报数据；公告只有日期没有时分，因此排除查询截止日当天公告。采集时间是系统实际入库时间，不等同于公告可用时间；缺失字段保持 null，不推算或填充。",
        }


    @router.post("/models/stock-pool/train")
    def train_stock_pool(
        payload: StockPoolModelTrainRequest,
        user: dict | None = Depends(auth_dependency),
    ):
        if user is None:
            raise HTTPException(status_code=401, detail="股票池模型必须使用登录账户训练")
        if payload.start_date >= payload.end_date:
            raise HTTPException(status_code=422, detail="开始日期必须早于结束日期")
        if payload.watchlist_id is None and payload.codes is None:
            raise HTTPException(status_code=422, detail="必须提供 codes 或 watchlist_id")
        if payload.watchlist_id is not None:
            session = SessionLocal()
            try:
                owned = session.execute(
                    text("SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id"),
                    {"id": payload.watchlist_id, "user_id": user["id"]},
                ).scalar_one_or_none()
                if owned is None:
                    raise HTTPException(status_code=404, detail="自选列表不存在或不属于当前账户")
                rows = session.execute(
                    text("SELECT stock_code FROM user_watchlist_stocks WHERE watchlist_id=:id ORDER BY stock_code"),
                    {"id": payload.watchlist_id},
                ).scalars().all()
            finally:
                session.close()
            if not rows:
                raise HTTPException(status_code=422, detail="所选自选列表为空")
            if payload.codes is not None:
                supplied = normalize_stock_pool(payload.codes)
                if set(supplied) != set(rows):
                    raise HTTPException(status_code=422, detail="codes 与所选自选列表内容不一致")
            codes = normalize_stock_pool(rows)
        else:
            try:
                codes = normalize_stock_pool(payload.codes or [])
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not _MODEL_TRAIN_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=503, detail="模型训练任务正在执行，请稍后重试", headers={"Retry-After": "10"})
        task_id = None
        heartbeat_stop = threading.Event()
        heartbeat_thread = None
        try:
            task_id = _create_stock_pool_training_task(owner_id=str(user["id"]), payload=payload, codes=codes)
            heartbeat_thread = threading.Thread(
                target=_run_stock_pool_training_heartbeat,
                kwargs={"task_id": task_id, "stop_event": heartbeat_stop},
                name=f"stock-pool-training-heartbeat-{task_id}",
                daemon=True,
            )
            heartbeat_thread.start()
            _raise_if_stock_pool_training_cancelled(task_id=task_id)
            bars = _load_bars(payload.start_date, payload.end_date, payload.source, payload.adjust_type, codes)
            _raise_if_stock_pool_training_cancelled(task_id=task_id)
            if bars.empty:
                raise HTTPException(status_code=422, detail="指定范围内没有匹配的历史行情数据")
            try:
                model = train_stock_pool_model(
                    bars, codes, horizon=payload.horizon,
                    minimum_samples=payload.minimum_samples, owner_id=str(user["id"]),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            _raise_if_stock_pool_training_cancelled(task_id=task_id)
            model["data_source"] = payload.source
            model["adjust_type"] = payload.adjust_type
            model["requested_period"] = [payload.start_date.isoformat(), payload.end_date.isoformat()]
            try:
                immutable_path, artifact_sha, artifact_version = store_model_artifact(
                    model, owner_id=str(user["id"]),
                    pool_id=model["stock_pool_id"], horizon_days=payload.horizon,
                )
            except ModelLifecycleError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            model["artifact_version"] = artifact_version
            artifact = json.dumps(model, ensure_ascii=False, allow_nan=False)
            path = _stock_pool_model_path(model["stock_pool_id"], payload.horizon)
            path.parent.mkdir(parents=True, exist_ok=True)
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
            response = {
                "model_version": model["model_version"], "stock_pool": model["stock_pool"],
                "stock_pool_id": model["stock_pool_id"], "horizon": model["horizon"],
                "trained_at": model["trained_at"], "train_period": model["train_period"],
                "validation_period": model["validation_period"], "test_period": model["test_period"],
                "sample_counts": model["sample_counts"],
                "feature_missingness": model["feature_missingness"],
                "validation_metrics": model["validation_metrics"],
                "test_metrics": model["test_metrics"], "model_file": path.name,
                "immutable_artifact_version": artifact_version, "artifact_sha256": artifact_sha,
                "pipeline_fingerprint": model["pipeline_fingerprint"],
                "probability_note": model["probability_note"], "training_task_id": task_id,
            }
            _raise_if_stock_pool_training_cancelled(task_id=task_id)
            _finish_stock_pool_training_task(task_id=task_id, status="succeeded", result=response)
            return response
        except HTTPException as exc:
            if task_id is not None:
                if _stock_pool_training_cancel_requested(task_id=task_id):
                    try:
                        _finish_stock_pool_training_task(task_id=task_id, status="cancelled", error_code="user_cancelled")
                    except Exception:
                        logging.getLogger(__name__).exception("stock_pool_training_task_cancel_record_failed",
                            extra={"training_task_id": task_id})
                else:
                    _record_stock_pool_training_failure(task_id, f"http_{exc.status_code}")
            raise
        except Exception as exc:
            if task_id is not None:
                if _stock_pool_training_cancel_requested(task_id=task_id):
                    try:
                        _finish_stock_pool_training_task(
                            task_id=task_id, status="cancelled", error_code="user_cancelled",
                        )
                    except Exception:
                        logging.getLogger(__name__).exception(
                            "stock_pool_training_task_cancel_record_failed",
                            extra={"training_task_id": task_id},
                        )
                else:
                    _record_stock_pool_training_failure(task_id, type(exc).__name__[:80])
            raise
        finally:
            heartbeat_stop.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=2)
            _MODEL_TRAIN_LOCK.release()

    @router.post("/models/stock-pool/training-tasks/{task_id}/cancel")
    def cancel_stock_pool_training_task(task_id: int, user: dict | None = Depends(auth_dependency)):
        if user is None:
            raise HTTPException(status_code=401, detail="取消训练任务必须使用登录账户")
        if isinstance(task_id, bool) or task_id < 1:
            raise HTTPException(status_code=422, detail="训练任务 ID 无效")
        with SessionLocal() as session:
            with session.begin():
                row = session.execute(text("""
                    SELECT status FROM stock_pool_training_tasks
                    WHERE id=:id AND owner_id=:owner
                """), {"id": task_id, "owner": str(user["id"])}).mappings().first()
                if row is None:
                    raise HTTPException(status_code=404, detail="训练任务不存在")
                if row["status"] != "running":
                    raise HTTPException(status_code=409, detail="只有运行中的训练任务可以请求取消")
                updated = session.execute(text("""
                    UPDATE stock_pool_training_tasks SET cancel_requested=1
                    WHERE id=:id AND owner_id=:owner AND status='running' AND cancel_requested=0
                """), {"id": task_id, "owner": str(user["id"])})
                if updated.rowcount != 1:
                    raise HTTPException(status_code=409, detail="训练任务状态已变化，无法取消")
        _append_stock_pool_training_task_log(task_id=task_id, owner_id=str(user["id"]), event="cancel_requested", message="用户请求取消训练任务")
        return {"task_id": task_id, "status": "cancellation_requested",
                "note": "训练将在下一个安全检查点停止；当前正在执行的计算不会被强制中断。"}


    @router.get("/models/stock-pool/training-tasks/{task_id}/logs")
    def list_stock_pool_training_task_logs(task_id: int, limit: int = Query(default=100, ge=1, le=200),
                                           user: dict | None = Depends(auth_dependency)):
        if user is None:
            raise HTTPException(status_code=401, detail="训练任务日志必须使用登录账户")
        if isinstance(task_id, bool) or task_id < 1:
            raise HTTPException(status_code=422, detail="训练任务 ID 无效")
        with SessionLocal() as session:
            owned = session.execute(text("""
                SELECT id FROM stock_pool_training_tasks WHERE id=:id AND owner_id=:owner
            """), {"id":task_id,"owner":str(user["id"])}).scalar_one_or_none()
            if owned is None:
                raise HTTPException(status_code=404, detail="训练任务不存在或不属于当前账户")
            rows = session.execute(text("""
                SELECT event,message,created_at FROM stock_pool_training_task_logs
                WHERE task_id=:id AND owner_id=:owner ORDER BY id DESC LIMIT :limit
            """), {"id":task_id,"owner":str(user["id"]),"limit":limit}).mappings().all()
        return {"task_id":task_id,"items":[{"event":r["event"],"message":r["message"],
                "created_at":r["created_at"].isoformat() if r["created_at"] else None} for r in reversed(rows)]}


    @router.get("/models/stock-pool/training-tasks")
    def list_stock_pool_training_tasks(
        limit: int = Query(default=20, ge=1, le=100),
        user: dict | None = Depends(auth_dependency),
    ):
        if user is None:
            raise HTTPException(status_code=401, detail="训练任务列表必须使用登录账户")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT id,status,source,adjust_type,start_date,end_date,horizon,
                       stock_pool_id,request_json,result_json,error_code,created_at,started_at,finished_at,heartbeat_at,cancel_requested
                FROM stock_pool_training_tasks WHERE owner_id=:owner
                ORDER BY created_at DESC,id DESC LIMIT :limit
            """), {"owner": str(user["id"]), "limit": limit}).mappings().all()
        items = []
        for row in rows:
            request_integrity = "valid"
            try:
                request = _load_stock_pool_task_snapshot(row["request_json"])
            except (TypeError, ValueError):
                # Keep the persisted task visible, but never derive a stock count
                # from a malformed, ambiguous, or non-finite request snapshot.
                request = {}
                request_integrity = "invalid"
            codes = request.get("codes")
            if not isinstance(codes, list) or any(not isinstance(code, str) for code in codes):
                request_integrity = "invalid"
                codes = []
            result_integrity = "valid"
            try:
                result = (
                    _load_stock_pool_task_snapshot(row["result_json"])
                    if row["result_json"] else None
                )
            except (TypeError, ValueError):
                result = None
                result_integrity = "invalid"
            heartbeat_at = row["heartbeat_at"]
            task_status = row["status"]
            task_integrity = "valid"
            finished_at = row["finished_at"]
            error_code = row["error_code"]
            if task_status == "succeeded":
                if result is None or error_code is not None or finished_at is None:
                    task_integrity = "invalid"
            elif task_status in {"failed", "cancelled"}:
                if result is not None or not isinstance(error_code, str) or not error_code.strip() or finished_at is None:
                    task_integrity = "invalid"
            elif task_status == "running":
                if result is not None or error_code is not None or finished_at is not None:
                    task_integrity = "invalid"
            else:
                task_integrity = "invalid"
            if task_integrity == "invalid":
                # Preserve the task row for diagnosis, but do not expose a
                # success payload whose persisted lifecycle state is inconsistent.
                result = None
                result_integrity = "invalid"
            items.append({
                "id": row["id"], "status": task_status, "task_integrity": task_integrity,
                "cancel_requested": bool(row["cancel_requested"]), "source": row["source"],
                "adjust_type": row["adjust_type"], "start_date": row["start_date"].isoformat(),
                "end_date": row["end_date"].isoformat(), "horizon": row["horizon"],
                "stock_pool_id": row["stock_pool_id"], "stock_count": len(codes),
                "request_integrity": request_integrity, "result_integrity": result_integrity,
                "result": result, "error_code": row["error_code"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                "started_at": row["started_at"].isoformat() if row["started_at"] else None,
                "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
                "heartbeat_at": heartbeat_at.isoformat() if heartbeat_at else None,
                "is_stale": _stock_pool_training_task_is_stale(
                    status=row["status"], heartbeat_at=heartbeat_at
                ),
            })
        return {"items": items, "count": len(items), "limit": limit}


    @router.get("/models/stock-pool/features")
    def stock_pool_feature_catalog(
        training_task_id: int | None = Query(default=None, ge=1),
        user: dict | None = Depends(auth_dependency),
    ):
        if user is None:
            raise HTTPException(status_code=401, detail="模型特征目录必须使用登录账户")
        catalog = feature_catalog()
        if training_task_id is None:
            return catalog
        with SessionLocal() as session:
            row = session.execute(text("""
                SELECT status, result_json
                FROM stock_pool_training_tasks
                WHERE id=:task_id AND owner_id=:owner_id
            """), {"task_id": training_task_id, "owner_id": str(user["id"])}).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="训练任务不存在或不属于当前账户")
        if row["status"] != "succeeded" or not row["result_json"]:
            raise HTTPException(status_code=409, detail="训练任务尚无成功的特征缺失率观测")
        try:
            result = _load_stock_pool_task_snapshot(row["result_json"])
            observation = result.get("feature_missingness")
            rates = observation.get("rates") if isinstance(observation, dict) else None
            sample_count = observation.get("sample_count") if isinstance(observation, dict) else None
            period = observation.get("period") if isinstance(observation, dict) else None
            expected_features = {feature["name"] for feature in catalog["features"]}
            if (
                not isinstance(rates, dict)
                or set(rates) != expected_features
                or isinstance(sample_count, bool)
                or not isinstance(sample_count, int)
                or sample_count < 1
                or not isinstance(period, list)
                or len(period) != 2
                or any(not isinstance(value, str) for value in period)
                or not isinstance(observation.get("measurement"), str)
                or observation.get("measurement")
                    != "before_required_feature_row_filter_and_optional_zero_fill"
            ):
                raise ValueError("训练任务缺失率观测结构无效")
            try:
                period_dates = [date.fromisoformat(value) for value in period]
            except ValueError as exc:
                raise ValueError("训练任务缺失率日期范围无效") from exc
            if period_dates[0] > period_dates[1]:
                raise ValueError("训练任务缺失率日期范围倒置")
            for feature in catalog["features"]:
                rate = rates[feature["name"]]
                if (
                    isinstance(rate, bool)
                    or not isinstance(rate, (int, float))
                    or not math.isfinite(rate)
                    or not 0 <= rate <= 1
                ):
                    raise ValueError("训练任务缺少有效的逐特征缺失率")
                feature["missing_rate"] = float(rate)
                feature["missing_rate_status"] = "observed_on_training_dataset"
        except (TypeError, ValueError, AttributeError) as exc:
            raise HTTPException(status_code=409, detail="训练任务的特征缺失率观测不可用或已损坏") from exc
        catalog["dataset_observation"] = {
            "training_task_id": training_task_id,
            "sample_count": sample_count,
            "period": period,
            "measurement": observation.get("measurement"),
        }
        return catalog


    @router.get("/models/stock-pool/monitoring")
    def stock_pool_prediction_monitoring(
        pool_id: str = Query(..., min_length=16, max_length=16),
        horizon: int = Query(default=5, ge=1, le=60),
        limit: int = Query(default=30, ge=1, le=100),
        user: dict | None = Depends(auth_dependency),
    ):
        if user is None:
            raise HTTPException(status_code=401, detail="模型监控必须使用登录账户")
        if not re.fullmatch(r"[a-f0-9]{16}", pool_id):
            raise HTTPException(status_code=422, detail="股票池模型标识无效")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT model_version,status,error_code,feature_missingness_json,input_drift_json,
                       prediction_distribution_json,created_at
                FROM ml_stock_pool_prediction_monitor_events
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                ORDER BY id DESC LIMIT :limit
            """), {"owner":str(user["id"]),"pool":pool_id,"horizon":horizon,"limit":limit}).mappings().all()
        items = []
        for row in reversed(rows):
            try:
                missing = _load_stock_pool_task_snapshot(row["feature_missingness_json"])
                drift = _load_stock_pool_task_snapshot(row["input_drift_json"])
                distribution = _load_stock_pool_task_snapshot(row["prediction_distribution_json"])
            except (TypeError, ValueError):
                missing, drift, distribution = {}, {}, {}
            items.append({"model_version":row["model_version"],"status":row["status"],
                          "error_code":row["error_code"],"feature_missingness":missing,
                          "input_drift":drift,"prediction_distribution":distribution,
                          "created_at":row["created_at"].isoformat() if row["created_at"] else None})
        successful = [item for item in items if item["status"] == "succeeded"
                      and isinstance(item["prediction_distribution"].get("mean"), (int,float))]
        prior = successful[:-1][-20:]
        baseline_mean = sum(item["prediction_distribution"]["mean"] for item in prior) / len(prior) if prior else None
        if successful:
            current = successful[-1]["prediction_distribution"].get("mean")
            successful[-1]["prediction_drift"] = {
                "baseline_observations":len(prior),"baseline_mean_probability":baseline_mean,
                "current_mean_probability":current,
                "mean_probability_delta":current-baseline_mean if baseline_mean is not None and current is not None else None,
                "measurement":"rolling_prior_successful_inference_observations",
            }
        return {"pool_id":pool_id,"horizon":horizon,"items":items,"count":len(items)}


    @router.get("/predictions/stock-pool")
    def stock_pool_predictions(
        pool_id: str = Query(min_length=16, max_length=16),
        horizon: int = Query(default=5, ge=1, le=60),
        limit: int | None = Query(default=None, ge=1, le=100),
        min_probability: float | None = Query(default=None, ge=0.0, le=1.0),
        user: dict | None = Depends(auth_dependency),
    ):
        if user is None:
            raise HTTPException(status_code=401, detail="股票池推荐必须使用登录账户")
        session = SessionLocal()
        try:
            try:
                model = load_champion_model(
                    session, owner_id=str(user["id"]),
                    pool_id=pool_id, horizon_days=horizon,
                )
            except ModelLifecycleError as exc:
                _safe_record_stock_pool_prediction_monitor_event(
                    owner_id=str(user["id"]), pool_id=pool_id, horizon=horizon,
                    model_version="unavailable", status="failed",
                    error_code="model_lifecycle_unavailable",
                )
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if model is None:
                path = _stock_pool_model_path(pool_id, horizon)
                if not path.is_file():
                    raise HTTPException(status_code=404, detail="该股票池尚未训练模型")
                try:
                    model = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    _safe_record_stock_pool_prediction_monitor_event(
                        owner_id=str(user["id"]), pool_id=pool_id, horizon=horizon,
                        model_version="unavailable", status="failed",
                        error_code="model_artifact_unavailable",
                    )
                    raise HTTPException(status_code=500, detail="股票池模型文件无法读取") from exc
                if model.get("stock_pool_id") != pool_id:
                    raise HTTPException(status_code=409, detail="模型股票池标识不匹配")
                if str(model.get("owner_id")) != str(user["id"]):
                    raise HTTPException(status_code=404, detail="股票池模型不存在")
        finally:
            session.close()
        source = model.get("data_source", "baostock")
        adjust_type = model.get("adjust_type", "qfq")
        session = SessionLocal()
        try:
            stocks = session.query(Stock).filter(Stock.code.in_(model["stock_pool"])).all()
            metadata = {
                row.code: {"name": row.name, "market": row.market, "industry": row.industry}
                for row in stocks
            }
        finally:
            session.close()
        try:
            serving_history, latest_date = _load_recent_verified_stock_pool_bars(
                model["stock_pool"], source, adjust_type,
            )
            serving_model = train_stock_pool_model(
                serving_history, model["stock_pool"],
                horizon=horizon,
                minimum_samples=int(model.get("minimum_samples", 1000)),
                owner_id=str(user["id"]),
            )
            if serving_model["pipeline_fingerprint"] != model.get("pipeline_fingerprint"):
                raise HTTPException(
                    status_code=409,
                    detail="当前服务端训练流水线与冠军模型契约不一致",
                )
            deployment = model.get("deployment_params") or {}
            effective_limit = limit if limit is not None else int(deployment.get("top_n", 20))
            effective_threshold = (
                min_probability if min_probability is not None
                else float(deployment.get("min_probability", 0.0))
            )
            items = recommend_stock_pool(
                serving_history, serving_model, limit=effective_limit,
                min_probability=effective_threshold,
            )
        except HTTPException as exc:
            _safe_record_stock_pool_prediction_monitor_event(
                owner_id=str(user["id"]), pool_id=pool_id, horizon=horizon,
                model_version=str(model.get("model_version", "unknown")),
                status="failed", error_code=f"http_{exc.status_code}",
            )
            raise
        except ValueError as exc:
            _safe_record_stock_pool_prediction_monitor_event(
                owner_id=str(user["id"]), pool_id=pool_id, horizon=horizon,
                model_version=str(model.get("model_version", "unknown")),
                status="failed", error_code=type(exc).__name__[:80],
            )
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            _safe_record_stock_pool_prediction_monitor_event(
                owner_id=str(user["id"]), pool_id=pool_id, horizon=horizon,
                model_version=str(model.get("model_version", "unknown")),
                status="failed", error_code=type(exc).__name__[:80],
            )
            raise
        for item in items:
            item.update(metadata.get(item["code"], {}))
        probabilities = [float(item["up_probability"]) for item in items
                         if isinstance(item.get("up_probability"), (int, float))
                         and math.isfinite(float(item["up_probability"]))]
        input_drift = {}
        reference_means, reference_scales = model.get("means"), model.get("scales")
        current_means = serving_model.get("means")
        if all(isinstance(value, dict) for value in (reference_means, reference_scales, current_means)):
            shifts = {}
            for feature in serving_model.get("features", []):
                base, scale, current = reference_means.get(feature), reference_scales.get(feature), current_means.get(feature)
                if all(isinstance(value, (int, float)) and math.isfinite(float(value)) for value in (base, scale, current)) and abs(float(scale)) > 1e-12:
                    shifts[feature] = (float(current) - float(base)) / abs(float(scale))
            if shifts:
                input_drift = {
                    "measurement":"rolling_serving_window_mean_vs_champion_training_mean_in_champion_training_std",
                    "feature_standardized_mean_shift":shifts,
                    "mean_absolute_shift":sum(abs(value) for value in shifts.values())/len(shifts),
                    "max_absolute_shift":max(abs(value) for value in shifts.values()),
                }
        distribution = {
            "count":len(probabilities),
            "mean":sum(probabilities)/len(probabilities) if probabilities else None,
            "minimum":min(probabilities) if probabilities else None,
            "maximum":max(probabilities) if probabilities else None,
        }
        _safe_record_stock_pool_prediction_monitor_event(
            owner_id=str(user["id"]), pool_id=pool_id, horizon=horizon,
            model_version=str(model.get("model_version", "unknown")), status="succeeded",
            feature_missingness=serving_model.get("feature_missingness") or {},
            input_drift=input_drift, prediction_distribution=distribution,
        )
        return {
            "stock_pool": model["stock_pool"],
            "stock_pool_id": pool_id,
            "model_version": model["model_version"],
            "target": model["target"],
            "items": items,
            "note": model.get("probability_note", "模型概率为研究估计，不构成收益保证。"),
        }


    @router.get("/models/stock-pool/paired-comparisons")
    def list_stock_pool_paired_comparisons(
        pool_id: str = Query(..., min_length=16, max_length=16),
        horizon: int = Query(default=5, ge=1, le=60),
        limit: int = Query(default=20, ge=1, le=100),
        user: dict = Depends(current_user_dependency),
    ):
        if not re.fullmatch(r"[a-f0-9]{16}", pool_id):
            raise HTTPException(status_code=422, detail="股票池模型标识无效")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT id,candidate_version_id,incumbent_version_id,
                       common_start_date,status,created_at,updated_at
                FROM ml_stock_pool_paired_comparison_runs
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                ORDER BY id DESC LIMIT :limit
            """), {
                "owner": str(user["id"]), "pool": pool_id,
                "horizon": horizon, "limit": limit,
            }).mappings().all()
        return {"items": [dict(row) for row in rows]}

    @router.get("/models/stock-pool/paired-comparisons/{comparison_run_id}/metrics")
    def stock_pool_paired_comparison_metrics(
        comparison_run_id: int,
        through_trade_date: date = Query(...),
        user: dict = Depends(current_user_dependency),
    ):
        """Return paired candidate/incumbent evidence only to its owning account."""
        if isinstance(comparison_run_id, bool) or comparison_run_id <= 0:
            raise HTTPException(status_code=422, detail="paired comparison run ID 无效")
        owner_id = str(user["id"])
        with SessionLocal() as session:
            owned = session.execute(text("""
                SELECT id FROM ml_stock_pool_paired_comparison_runs
                WHERE id=:run AND owner_id=:owner
            """), {"run": comparison_run_id, "owner": owner_id}).scalar_one_or_none()
            if owned is None:
                raise HTTPException(status_code=404, detail="paired comparison run 不存在")
            try:
                from ashare.ml.model_lifecycle_comparison import load_paired_comparison_metrics
                return load_paired_comparison_metrics(
                    session,
                    comparison_run_id=comparison_run_id,
                    through_trade_date=through_trade_date,
                    minimum_observations=20,
                )
            except ModelLifecycleError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/models/stock-pool/lifecycle")
    def stock_pool_lifecycle_status(
        pool_id: str = Query(..., min_length=16, max_length=16),
        horizon: int = Query(default=5, ge=1, le=60),
        limit: int = Query(default=20, ge=1, le=100),
        user: dict = Depends(current_user_dependency),
    ):
        """Return only the signed-in owner's lifecycle, immutable versions and audit trail."""
        if not re.fullmatch(r"[a-f0-9]{16}", pool_id):
            raise HTTPException(status_code=422, detail="股票池模型标识无效")

        def decode_json(value):
            if isinstance(value, str):
                try:
                    return json.loads(value)
                except ValueError:
                    return None
            return value

        owner_id = str(user["id"])
        params = {"owner": owner_id, "pool": pool_id, "horizon": horizon, "limit": limit}
        with SessionLocal() as session:
            lifecycle = session.execute(text("""
                SELECT champion_version_id,previous_version_id,candidate_version_id,
                       rollout_state,rollout_started_at,version,updated_at
                FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), params).mappings().one_or_none()
            versions = session.execute(text("""
                SELECT id,model_version,state,closed_trades,evaluation_json,created_at
                FROM ml_stock_pool_model_versions
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                ORDER BY created_at DESC,id DESC LIMIT :limit
            """), params).mappings().all()
            audit_rows = session.execute(text("""
                SELECT action,from_version_id,to_version_id,reason,snapshot_json,created_at
                FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                ORDER BY created_at DESC,id DESC LIMIT :limit
            """), params).mappings().all()
            rollout_accounts = session.execute(text("""
                SELECT candidate_version_id,account_id,market_source,adjust_type,created_at
                FROM ml_stock_pool_rollout_accounts
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                ORDER BY candidate_version_id DESC LIMIT :limit
            """), params).mappings().all()

        lifecycle_payload = dict(lifecycle) if lifecycle is not None else {
            "champion_version_id": None,
            "previous_version_id": None,
            "candidate_version_id": None,
            "rollout_state": "inactive",
            "rollout_started_at": None,
            "version": 0,
            "updated_at": None,
        }
        return {
            "pool_id": pool_id,
            "horizon": horizon,
            "lifecycle": lifecycle_payload,
            "versions": [
                {
                    "id": row["id"],
                    "model_version": row["model_version"],
                    "state": row["state"],
                    "closed_trades": row["closed_trades"],
                    "evaluation": decode_json(row["evaluation_json"]),
                    "created_at": row["created_at"],
                }
                for row in versions
            ],
            "audit": [
                {
                    "action": row["action"],
                    "from_version_id": row["from_version_id"],
                    "to_version_id": row["to_version_id"],
                    "reason": row["reason"],
                    "snapshot": decode_json(row["snapshot_json"]),
                    "created_at": row["created_at"],
                }
                for row in audit_rows
            ],
            "rollout_accounts": [dict(row) for row in rollout_accounts],
        }

    @router.get("/models/stock-pool/shadow-predictions")
    def stock_pool_shadow_predictions(
        pool_id: str = Query(min_length=16, max_length=16),
        horizon: int = Query(default=5, ge=1, le=60),
        limit: int = Query(default=20, ge=1, le=100),
        user: dict | None = Depends(auth_dependency),
    ):
        if user is None:
            raise HTTPException(status_code=401, detail="候选模型推荐必须使用登录账户")
        session = SessionLocal()
        try:
            from ashare.ml.model_lifecycle_runtime import load_shadow_candidate_model
            try:
                model = load_shadow_candidate_model(
                    session, owner_id=str(user["id"]),
                    pool_id=pool_id, horizon_days=horizon,
                )
            except ModelLifecycleError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            session.close()
        source = model.get("data_source", "baostock")
        adjust_type = model.get("adjust_type", "qfq")
        session = SessionLocal()
        try:
            stocks = session.query(Stock).filter(Stock.code.in_(model["stock_pool"])).all()
            metadata = {
                row.code: {"name": row.name, "market": row.market, "industry": row.industry}
                for row in stocks
            }
        finally:
            session.close()
        try:
            serving_history, latest_date = _load_recent_verified_stock_pool_bars(
                model["stock_pool"], source, adjust_type,
            )
            serving_model = train_stock_pool_model(
                serving_history, model["stock_pool"],
                horizon=horizon,
                minimum_samples=int(model.get("minimum_samples", 1000)),
                owner_id=str(user["id"]),
            )
            if serving_model["pipeline_fingerprint"] != model.get("pipeline_fingerprint"):
                raise HTTPException(
                    status_code=409,
                    detail="当前服务端训练流水线与冠军模型契约不一致",
                )
            deployment = model.get("deployment_params")
            if not isinstance(deployment, dict):
                raise ValueError("候选模型缺少经 walk-forward 选择的部署参数")
            threshold = deployment.get("min_probability")
            top_n = deployment.get("top_n")
            if (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                    or not 0 <= threshold <= 1 or isinstance(top_n, bool)
                    or not isinstance(top_n, int) or not 1 <= top_n <= 100):
                raise ValueError("候选模型部署参数无效")
            items = recommend_stock_pool(
                serving_history, serving_model,
                limit=min(limit, top_n), min_probability=float(threshold),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        for item in items:
            item.update(metadata.get(item["code"], {}))
        candidate_id = int(model["_candidate_version_id"])
        return {
            "pool_id": pool_id,
            "horizon": horizon,
            "candidate_version_id": candidate_id,
            "model_version": model["model_version"],
            "artifact_version": model.get("artifact_version"),
            "inference_trained_through": latest_date.isoformat(),
            "deployment_params": model["deployment_params"],
            "paper_order_reason": f"stock-pool-model:{candidate_id}",
            "items": items,
            "note": "仅供绑定模拟账户进行候选模型灰度验证；该结果尚非冠军模型推荐。",
        }


    @router.post("/models/stock-pool/rollout-account")
    def bind_stock_pool_rollout_account(
        payload: StockPoolRolloutAccountRequest,
        user: dict | None = Depends(auth_dependency),
    ):
        if user is None:
            raise HTTPException(status_code=401, detail="绑定模拟账户必须使用登录账户")
        from ashare.ml.model_lifecycle_monitor import bind_rollout_account

        try:
            bind_rollout_account(
                owner_id=str(user["id"]),
                pool_id=payload.pool_id,
                horizon_days=payload.horizon,
                account_id=payload.account_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "pool_id": payload.pool_id,
            "horizon": payload.horizon,
            "account_id": payload.account_id,
            "binding_status": "bound",
        }

    @router.post("/models/stock-pool/optimize")
    def optimize_stock_pool_model(
        payload: StockPoolModelOptimizeRequest,
        user: dict | None = Depends(auth_dependency),
    ):
        if user is None:
            raise HTTPException(status_code=401, detail="模型优化必须使用登录账户")
        if payload.start_date >= payload.end_date:
            raise HTTPException(status_code=422, detail="开始日期必须早于结束日期")
        session = SessionLocal()
        try:
            try:
                model = load_champion_model(
                    session, owner_id=str(user["id"]),
                    pool_id=payload.pool_id, horizon_days=payload.horizon,
                )
            except ModelLifecycleError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            session.close()
        if model is None:
            path = _stock_pool_model_path(payload.pool_id, payload.horizon)
            if not path.is_file():
                raise HTTPException(status_code=404, detail="指定股票池模型不存在")
            try:
                model = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=500, detail="股票池模型文件无法读取") from exc
            if model.get("stock_pool_id") != payload.pool_id or str(model.get("owner_id")) != str(user["id"]):
                raise HTTPException(status_code=404, detail="股票池模型不存在")
        try:
            parameter_space = payload.validated_parameter_space()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if payload.objective == "win_rate" and payload.min_closed_trades < 30:
            raise HTTPException(status_code=422, detail="以交易胜率为目标时 min_closed_trades 至少为 30")
        task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
        if not task_store_dir:
            raise HTTPException(status_code=503, detail="回测任务存储目录未配置")
        if not _MODEL_OPTIMIZE_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=503, detail="模型优化任务正在执行，请稍后重试", headers={"Retry-After": "10"})
        compute_slot_acquired = False
        try:
            from ashare.web import _COMPUTE_REQUEST_SLOTS
            compute_slot_acquired = _COMPUTE_REQUEST_SLOTS.acquire(blocking=False)
            if not compute_slot_acquired:
                raise HTTPException(status_code=503, detail="研究计算资源繁忙，请稍后重试", headers={"Retry-After": "5"})
            from ashare.backtest.models import BacktestConfig
            from ashare.backtest.optimization_service import run_registered_optimization

            codes = list(model["stock_pool"])
            base_config = BacktestConfig(
                start_date=payload.start_date,
                end_date=payload.end_date,
                strategy_name="ml_stock_pool",
                strategy_params={
                    "pool_id": payload.pool_id,
                    "owner_id": str(user["id"]),
                    "horizon": payload.horizon,
                    "min_probability": 0.55,
                    "top_n": 10,
                    "minimum_samples": int(model.get("minimum_samples", 1000)),
                },
                codes=codes,
                stock_pool=codes,
                initial_cash=payload.initial_cash,
                source=model.get("data_source", "baostock"),
                signal_adjust_type=model.get("adjust_type", "qfq"),
                execution_adjust_type="none",
                max_position=0.95,
                max_single_weight=0.10,
                max_participation_rate=0.10,
            )
            base_config.commission_rate = 0.0003
            base_config.min_commission = 5.0
            base_config.stamp_duty_rate = 0.0005
            base_config.transfer_fee_rate = 0.00001
            base_config.slippage_rate = 0.001
            from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint
            minimum_samples = int(model.get("minimum_samples", 1000))
            expected_fingerprint = stock_pool_pipeline_fingerprint(
                horizon=payload.horizon, minimum_samples=minimum_samples,
                data_source=model.get("data_source", "baostock"),
                adjust_type=model.get("adjust_type", "qfq"),
            )
            if model.get("pipeline_fingerprint") != expected_fingerprint:
                raise HTTPException(
                    status_code=409,
                    detail="模型训练流水线版本已更新，请先重新训练股票池模型再执行晋级评估",
                )
            registered = run_registered_optimization(
                base_config,
                parameter_space,
                task_store_dir=task_store_dir,
                # Isolate durable optimization checkpoints by the exact
                # training/data contract so old folds cannot bypass new provenance gates.
                experiment_id=(
                    f"stock-pool-user-{user['id']}-{payload.pool_id}-"
                    f"{expected_fingerprint[:12]}"
                ),
                method="walk_forward",
                objective=payload.objective,
                max_combinations=payload.max_combinations,
                min_closed_trades=payload.min_closed_trades,
                train_window_days=payload.train_window_days,
                test_window_days=payload.test_window_days,
                step_days=payload.step_days,
                checkpoint_every=5,
                tags=["stock-pool", "walk-forward", "promotion-evidence"],
                notes="Account-scoped rolling-as-of model evaluation with explicit trading costs.",
            )
            result = registered["result"]
            deployment_validation = None
            deployment_validation_result = None
            try:
                from statistics import median
                from ashare.ml.model_lifecycle_evaluation import evaluation_from_walk_forward
                from ashare.ml.artifact_store import store_model_artifact
                from ashare.ml.model_lifecycle import register_candidate, begin_shadow_rollout

                if result.get("all_folds_successful") is not True:
                    raise ModelLifecycleError("参数搜索 walk-forward 存在失败折次，不能生成候选模型")
                successful = [fold for fold in result.get("folds", [])
                              if fold.get("status") == "ok" and isinstance(fold.get("selected_params"), dict)]
                if not successful:
                    raise ModelLifecycleError("没有成功的样本外折次可用于候选模型登记")
                deployment_params = {
                    "min_probability": float(median(
                        float(fold["selected_params"].get("min_probability", 0.55))
                        for fold in successful
                    )),
                    "top_n": int(round(median(
                        int(fold["selected_params"].get("top_n", 10))
                        for fold in successful
                    ))),
                }
                fixed_parameter_space = {
                    name: [value] for name, value in deployment_params.items()
                }
                deployment_validation = run_registered_optimization(
                    base_config,
                    fixed_parameter_space,
                    task_store_dir=task_store_dir,
                    experiment_id=(
                        f"stock-pool-deployment-{user['id']}-{payload.pool_id}-"
                        f"{expected_fingerprint[:12]}"
                    ),
                    method="walk_forward",
                    objective=payload.objective,
                    max_combinations=1,
                    min_closed_trades=0,
                    train_window_days=payload.train_window_days,
                    test_window_days=payload.test_window_days,
                    step_days=payload.step_days,
                    checkpoint_every=5,
                    tags=["stock-pool", "walk-forward", "fixed-deployment-validation"],
                    notes="Re-evaluate the exact median deployment parameters across every OOS fold.",
                )
                deployment_validation_result = deployment_validation["result"]
                if deployment_validation_result.get("all_folds_successful") is not True:
                    raise ModelLifecycleError("固定部署参数的 walk-forward 验证存在失败折次")
                evaluation = evaluation_from_walk_forward(
                    deployment_validation_result,
                    data_quality_passed=(
                        deployment_validation_result.get("data_quality_passed") is True
                    ),
                    # Each successful fixed-parameter fold carries loader-derived provenance:
                    # quality-approved bars and strictly earlier PIT snapshots.
                    point_in_time_fundamentals=(
                        deployment_validation_result.get("point_in_time_fundamentals") is True
                    ),
                    costs_included=all(value > 0 for value in (
                        base_config.commission_rate, base_config.min_commission,
                        base_config.stamp_duty_rate, base_config.transfer_fee_rate,
                        base_config.slippage_rate,
                    )),
                    pipeline_fingerprint=expected_fingerprint,
                    deployment_params=deployment_params,
                    deployment_policy="median_of_successful_walk_forward_fold_params",
                )
                deployment_model = dict(model)
                deployment_model.pop("artifact_version", None)
                deployment_model["deployment_params"] = deployment_params
                deployment_model["deployment_policy"] = "median_of_successful_walk_forward_fold_params"
                # Bind the exact OOS evidence into the immutable deployment
                # artifact so a changed evaluation cannot reuse the same version.
                deployment_model["oos_evaluation"] = evaluation
                immutable_path, artifact_sha, artifact_version = store_model_artifact(
                    deployment_model, owner_id=str(user["id"]),
                    pool_id=payload.pool_id, horizon_days=payload.horizon,
                )
                lifecycle_session = SessionLocal()
                try:
                    with lifecycle_session.begin():
                        candidate_id = register_candidate(
                            lifecycle_session, owner_id=str(user["id"]),
                            pool_id=payload.pool_id, horizon_days=payload.horizon,
                            model_version=artifact_version,
                            artifact_path=str(immutable_path),
                            evaluation=evaluation,
                            closed_trades=int(evaluation["closed_trades"]),
                        )
                        begin_shadow_rollout(
                            lifecycle_session, owner_id=str(user["id"]),
                            pool_id=payload.pool_id, horizon_days=payload.horizon,
                            candidate_version_id=candidate_id,
                            reason="walk-forward OOS 证据通过，进入模拟账户灰度",
                        )
                finally:
                    lifecycle_session.close()
                promotion = {
                    "promotion_status": "shadow",
                    "candidate_version_id": candidate_id,
                    "artifact_version": artifact_version,
                    "artifact_sha256": artifact_sha,
                    "deployment_params": deployment_params,
                    "deployment_validation_batch": deployment_validation["batch"],
                    "deployment_validation_result": deployment_validation_result,
                    "evaluation": evaluation,
                }
            except ModelLifecycleError as exc:
                promotion = {
                    "promotion_status": "not_eligible",
                    "promotion_block_reason": str(exc),
                }
                if deployment_validation is not None:
                    promotion["deployment_validation_batch"] = deployment_validation["batch"]
                    promotion["deployment_validation_result"] = deployment_validation_result
            return {
                "pool_id": payload.pool_id,
                "method": "walk_forward",
                "objective": payload.objective,
                "batch": registered["batch"],
                "result": result,
                **promotion,
                "note": "候选模型必须完成绑定模拟账户的净值灰度验证后才可晋级为冠军模型。",
            }
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"模型 walk-forward 优化失败：{type(exc).__name__}") from exc
        finally:
            if compute_slot_acquired:
                _COMPUTE_REQUEST_SLOTS.release()
            _MODEL_OPTIMIZE_LOCK.release()

    return router
