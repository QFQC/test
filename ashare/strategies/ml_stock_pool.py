"""Historical model-driven strategy for the existing paper backtest engine."""
from __future__ import annotations

import json
import re

import pandas as pd

from ashare.ml.probability_model import predict_candidates
from ashare.ml.stock_pool_pipeline import (
    stock_pool_pipeline_fingerprint,
    train_stock_pool_model,
    rolling_training_history,
)
from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_models import StrategySignal


_WALK_FORWARD_MODEL_CACHE: dict[tuple, dict] = {}


def clear_walk_forward_model_cache() -> None:
    _WALK_FORWARD_MODEL_CACHE.clear()


class MLStockPoolStrategy(BaseStrategy):
    name = "ml_stock_pool"
    description = "Use a previously trained stock-pool probability model in historical simulation."
    category = "machine_learning"
    default_params = {
        "pool_id": "",
        # Injected by authenticated API routes; direct CLI/service callers must
        # provide an explicit trusted owner context as well.
        "owner_id": None,
        "horizon": 5,
        "min_probability": 0.55,
        "top_n": 10,
        "minimum_samples": 1000,
    }

    def validate_params(self):
        super().validate_params()
        pool_id = self.params.get("pool_id")
        if not isinstance(pool_id, str) or not re.fullmatch(r"[a-f0-9]{16}", pool_id):
            raise ValueError("ml_stock_pool 必须提供有效 pool_id")
        horizon = self.params.get("horizon")
        if isinstance(horizon, bool) or not isinstance(horizon, int) or not 1 <= horizon <= 60:
            raise ValueError("horizon 必须为 1–60")
        threshold = self.params.get("min_probability")
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
            raise ValueError("min_probability 必须在 0 到 1 之间")
        top_n = self.params.get("top_n")
        if isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 100:
            raise ValueError("top_n 必须为 1–100")
        minimum_samples = self.params.get("minimum_samples")
        if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or not 100 <= minimum_samples <= 2_000_000:
            raise ValueError("minimum_samples 必须为 100–2,000,000")

    def _load_model(self):
        owner_id = self.params.get("owner_id")
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("股票池模型回测必须提供已验证的 owner_id")
        # Resolve through the same artifact-path helper used by the training API.
        from ashare.ml.api import _stock_pool_model_path

        path = _stock_pool_model_path(
            self.params["pool_id"], self.params["horizon"]
        )
        if not path.is_file():
            raise ValueError("指定股票池模型不存在，请先训练模型")
        try:
            model = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("股票池模型文件无法读取") from exc
        expected_fingerprint = stock_pool_pipeline_fingerprint(
            horizon=self.params["horizon"],
            minimum_samples=self.params["minimum_samples"],
            data_source=model.get("data_source", "baostock"),
            adjust_type=model.get("adjust_type", "qfq"),
        )
        if model.get("pipeline_fingerprint") != expected_fingerprint:
            raise ValueError("股票池模型训练流水线指纹不匹配，拒绝回测")
        if (
            model.get("stock_pool_id") != self.params["pool_id"]
            or not isinstance(model.get("owner_id"), str)
            or model["owner_id"] != owner_id
            or model.get("universe_scope") != "user_selected_stock_pool"
            or model.get("horizon") != self.params["horizon"]
        ):
            raise ValueError("股票池模型标识或预测周期不匹配")
        return model

    def generate_signals(self, context):
        if context.execute_date is None:
            raise ValueError("模型策略需要明确的下一交易日 execute_date")
        model = self._load_model()
        model_codes = set(model.get("stock_pool", []))
        context_codes = set(context.stock_pool or model_codes)
        if not model_codes or not model_codes.issubset(context_codes):
            raise ValueError("回测股票池必须包含模型训练时的完整股票池")
        history = context.get_market_snapshot()
        history = history[history["code"].astype(str).isin(model_codes)].copy()
        if history.empty:
            return []
        # Refit every signal date using the same rolling 240-calendar-day
        # as-of window as the live serving endpoint. The stored artifact is a
        # versioned pipeline/universe contract, never a future-trained weight set.
        history = rolling_training_history(history, context.signal_date)
        if history.empty:
            return []
        history_start = pd.to_datetime(history["trade_date"]).min().date().isoformat()
        source_key = str(history["source"].iloc[-1]) if "source" in history.columns else ""
        adjust_key = str(history["adjust_type"].iloc[-1]) if "adjust_type" in history.columns else ""
        cache_key = (
            self.params["pool_id"],
            context.signal_date.isoformat(),
            history_start,
            source_key,
            adjust_key,
            self.params["horizon"],
            self.params["minimum_samples"],
        )
        walk_forward_model = _WALK_FORWARD_MODEL_CACHE.get(cache_key)
        cached_asof = (
            walk_forward_model.get("_asof_date")
            if isinstance(walk_forward_model, dict) else None
        )
        current_asof = context.signal_date.isoformat()
        # A model cached by a later-starting backtest must never leak into an
        # earlier historical run sharing the same pool/month cache key.
        if not isinstance(cached_asof, str) or cached_asof > current_asof:
            try:
                walk_forward_model = train_stock_pool_model(
                    history,
                    sorted(model_codes),
                    horizon=self.params["horizon"],
                    minimum_samples=self.params["minimum_samples"],
                    owner_id=model.get("owner_id"),
                )
            except ValueError:
                return []
            walk_forward_model["_asof_date"] = current_asof
            _WALK_FORWARD_MODEL_CACHE[cache_key] = walk_forward_model
            if len(_WALK_FORWARD_MODEL_CACHE) > 128:
                _WALK_FORWARD_MODEL_CACHE.pop(next(iter(_WALK_FORWARD_MODEL_CACHE)))
        candidates = predict_candidates(
            history, walk_forward_model, limit=min(100, len(model_codes))
        )
        # Do not treat a stale last bar from a suspended/missing session as a
        # current-day signal. The backtest engine will apply its own status,
        # liquidity and execution checks after this signal-date gate.
        candidates = [
            item for item in candidates
            if item["trade_date"] == context.signal_date.isoformat()
        ]
        if not candidates:
            # Insufficient warm-up history is not a sell signal.
            return []
        ranked = [
            item for item in candidates
            if float(item["up_probability"]) >= float(self.params["min_probability"])
        ]
        selected = ranked[: self.params["top_n"]]
        selected_codes = {item["code"] for item in selected}
        present_codes = {item["code"] for item in candidates}
        weight = 1.0 / len(selected) if selected else 0.0
        signals = []
        for item in selected:
            signals.append(StrategySignal(
                code=item["code"],
                signal_date=context.signal_date,
                execute_date=context.execute_date,
                action="buy",
                score=float(item["up_probability"]),
                target_weight=weight,
                reason=(
                    f"股票池模型上涨概率估计 {item['up_probability']:.1%}；"
                    f"预测周期 {self.params['horizon']} 个交易日"
                ),
                metadata={
                    "pool_id": self.params["pool_id"],
                    "pipeline_fingerprint": walk_forward_model.get("pipeline_fingerprint"),
                    "risk_level": item.get("risk_level"),
                    "drivers": item.get("drivers", []),
                },
            ))
        for code in sorted(present_codes - selected_codes):
            signals.append(StrategySignal(
                code=code,
                signal_date=context.signal_date,
                execute_date=context.execute_date,
                action="sell",
                score=0.0,
                reason="该股票已不在模型当前推荐集合中，执行模拟调仓退出",
                metadata={"pool_id": self.params["pool_id"]},
            ))
        return signals
