"""Simple, time-ordered A-share upside-probability baseline.

The target is explicitly defined as a positive close-to-close return over the
next N trading sessions. Probabilities are research estimates, not guarantees.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd

MODEL_VERSION = "logistic-baseline-2"
FEATURES = (
    "return_1d",
    "return_5d",
    "return_20d",
    "ma5_gap",
    "ma20_gap",
    "ma60_gap",
    "volatility_20d",
    "volume_ratio_20d",
    "intraday_range",
    "turnover_rate",
    "log_pe_ttm",
    "log_pb_mrq",
    "roe",
    "debt_to_assets",
    "revenue_growth",
    "profit_growth",
    "gross_margin",
    "current_ratio",
    "quick_ratio",
    "operating_cashflow_to_revenue",
    "log_eps",
    "log_bps",
)


_FEATURE_LABELS = {
    "return_1d": "近1日收益",
    "return_5d": "近5日收益",
    "return_20d": "近20日收益",
    "ma5_gap": "收盘价相对MA5",
    "ma20_gap": "收盘价相对MA20",
    "ma60_gap": "收盘价相对MA60",
    "volatility_20d": "20日波动率",
    "volume_ratio_20d": "成交量相对20日均量",
    "intraday_range": "日内振幅",
    "turnover_rate": "换手率",
    "log_pe_ttm": "市盈率",
    "log_pb_mrq": "市净率",
    "roe": "净资产收益率",
    "debt_to_assets": "资产负债率",
    "revenue_growth": "营收增长率",
    "profit_growth": "净利润增长率",
    "gross_margin": "毛利率",
    "current_ratio": "流动比率",
    "quick_ratio": "速动比率",
    "operating_cashflow_to_revenue": "经营现金流/营收",
    "log_eps": "每股收益",
    "log_bps": "每股净资产",
}
_OPTIONAL_FEATURES = (
    "turnover_rate", "log_pe_ttm", "log_pb_mrq", "roe",
    "debt_to_assets", "revenue_growth", "profit_growth", "gross_margin",
    "current_ratio", "quick_ratio", "operating_cashflow_to_revenue",
    "log_eps", "log_bps",
)


def feature_catalog() -> dict[str, Any]:
    """Expose the exact model feature contract without inventing dataset observations."""
    definitions = []
    fundamental_features = {
        "roe", "debt_to_assets", "revenue_growth", "profit_growth",
        "gross_margin", "current_ratio", "quick_ratio",
        "operating_cashflow_to_revenue", "log_eps", "log_bps",
    }
    valuation_features = {"log_pe_ttm", "log_pb_mrq"}
    for name in FEATURES:
        if name in fundamental_features:
            source = "point_in_time_fundamental"
            availability = "strictly_before_signal_date"
        elif name in valuation_features:
            source = "daily_valuation_input"
            availability = "signal_date_input; upstream PIT evidence required"
        elif name == "turnover_rate":
            source = "daily_market_input"
            availability = "signal_date_input"
        else:
            source = "daily_market_derived"
            availability = "computed_from_bars_through_signal_date"
        optional = name in _OPTIONAL_FEATURES
        definitions.append({
            "name": name,
            "label": _FEATURE_LABELS[name],
            "source": source,
            "pit_availability": availability,
            "required": not optional,
            "missing_value_policy": "zero_fill" if optional else "drop_sample",
            "missing_rate": None,
            "missing_rate_status": "requires_dataset_observation",
        })
    return {
        "model_version": MODEL_VERSION,
        "feature_contract_version": "logistic-baseline-2-features-v1",
        "feature_count": len(definitions),
        "features": definitions,
        "missing_rate_note": "目录不伪造训练集缺失率；缺失率须从具体训练数据快照计算。",
    }


def _feature_frame(bars: pd.DataFrame, horizon: int) -> pd.DataFrame:
    required = {"code", "trade_date", "open", "high", "low", "close", "volume"}
    missing = sorted(required - set(bars.columns))
    if missing:
        raise ValueError(f"行情数据缺少字段：{missing}")
    if horizon < 1 or horizon > 60:
        raise ValueError("预测周期必须为 1–60 个交易日")
    frame = bars.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame = frame.dropna(subset=["code", "trade_date", "close", "volume"])
    frame = frame[(frame["close"] > 0) & (frame["volume"] >= 0)]
    frame = frame.sort_values(["code", "trade_date"], kind="stable")
    groups = []
    for code, group in frame.groupby("code", sort=False):
        item = group.copy()
        close = pd.to_numeric(item["close"], errors="coerce")
        volume = pd.to_numeric(item["volume"], errors="coerce")
        daily_return = close.pct_change(fill_method=None)
        ma5 = close.rolling(5, min_periods=5).mean()
        ma20 = close.rolling(20, min_periods=20).mean()
        ma60 = close.rolling(60, min_periods=40).mean()
        volume20 = volume.rolling(20, min_periods=10).mean()
        item["return_1d"] = daily_return
        item["return_5d"] = close.pct_change(5, fill_method=None)
        item["return_20d"] = close.pct_change(20, fill_method=None)
        item["ma5_gap"] = close / ma5 - 1
        item["ma20_gap"] = close / ma20 - 1
        item["ma60_gap"] = close / ma60 - 1
        item["volatility_20d"] = daily_return.rolling(20, min_periods=10).std()
        item["volume_ratio_20d"] = volume / volume20.replace(0, np.nan)
        high = pd.to_numeric(item["high"], errors="coerce")
        low = pd.to_numeric(item["low"], errors="coerce")
        item["intraday_range"] = (high - low) / close
        item["turnover_rate"] = pd.to_numeric(
            item.get("turn", pd.Series(np.nan, index=item.index)), errors="coerce"
        )
        pe = pd.to_numeric(
            item.get("pe_ttm", pd.Series(np.nan, index=item.index)), errors="coerce"
        )
        pb = pd.to_numeric(
            item.get("pb_mrq", pd.Series(np.nan, index=item.index)), errors="coerce"
        )
        item["log_pe_ttm"] = np.log1p(pe.clip(lower=0))
        item["log_pb_mrq"] = np.log1p(pb.clip(lower=0))
        for fundamental in (
            "roe", "debt_to_assets", "revenue_growth", "profit_growth",
            "gross_margin", "current_ratio", "quick_ratio",
            "operating_cashflow_to_revenue",
        ):
            item[fundamental] = pd.to_numeric(
                item.get(fundamental, pd.Series(np.nan, index=item.index)),
                errors="coerce",
            )
        eps = pd.to_numeric(item.get("eps", pd.Series(np.nan, index=item.index)), errors="coerce")
        bps = pd.to_numeric(item.get("bps", pd.Series(np.nan, index=item.index)), errors="coerce")
        item["log_eps"] = np.sign(eps) * np.log1p(eps.abs())
        item["log_bps"] = np.sign(bps) * np.log1p(bps.abs())
        item["target_date"] = item["trade_date"].shift(-horizon)
        item["target"] = (close.shift(-horizon) > close).astype(float)
        item.loc[item["target_date"].isna(), "target"] = np.nan
        item["code"] = str(code)
        groups.append(item)
    if not groups:
        raise ValueError("没有可用于训练的行情数据")
    result = pd.concat(groups, ignore_index=True)
    result = result.replace([np.inf, -np.inf], np.nan)
    return result


def _sigmoid(values: np.ndarray) -> np.ndarray:
    clipped = np.clip(values, -35, 35)
    return 1.0 / (1.0 + np.exp(-clipped))


def _fit_logistic(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    weights = np.zeros(x.shape[1], dtype=float)
    rate = 0.08
    penalty = 0.001
    for _ in range(300):
        probability = _sigmoid(x @ weights)
        gradient = (x.T @ (probability - y)) / len(y)
        gradient[1:] += penalty * weights[1:]
        weights -= rate * gradient
    return weights


def _fit_platt_calibration(logits: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """Fit a two-parameter sigmoid calibrator on the chronological validation set."""
    if len(np.unique(y)) != 2 or len(y) < 50:
        return 0.0, 1.0
    design = np.column_stack([np.ones(len(logits)), np.clip(logits, -20, 20)])
    parameters = np.array([0.0, 1.0], dtype=float)
    for _ in range(500):
        probability = _sigmoid(design @ parameters)
        gradient = (design.T @ (probability - y)) / len(y)
        gradient[1] += 0.01 * (parameters[1] - 1.0)
        parameters -= 0.05 * gradient
    return float(parameters[0]), float(parameters[1])


def _metrics(y: np.ndarray, probability: np.ndarray) -> dict[str, float | None]:
    probability = np.clip(probability, 1e-7, 1 - 1e-7)
    prediction = probability >= 0.5
    brier = float(np.mean((probability - y) ** 2))
    logloss = float(-np.mean(y * np.log(probability) + (1 - y) * np.log(1 - probability)))
    positives = int(np.sum(y == 1))
    negatives = int(np.sum(y == 0))
    auc = None
    if positives and negatives:
        order = np.argsort(probability, kind="stable")
        ranks = np.empty(len(order), dtype=float)
        ranks[order] = np.arange(1, len(order) + 1)
        auc = float((ranks[y == 1].sum() - positives * (positives + 1) / 2) / (positives * negatives))
    return {
        "samples": int(len(y)),
        "positive_rate": float(np.mean(y)),
        "accuracy": float(np.mean(prediction == y)),
        "brier_score": brier,
        "log_loss": logloss,
        "roc_auc": auc,
    }


def train_probability_model(
    bars: pd.DataFrame,
    *,
    horizon: int = 5,
    minimum_samples: int = 1000,
) -> dict[str, Any]:
    """Train a small logistic baseline with chronological, purged splits."""
    frame = _feature_frame(bars, horizon)
    labeled = frame.copy()
    optional_features = list(_OPTIONAL_FEATURES)
    labeled[optional_features] = labeled[optional_features].fillna(0)
    labeled = labeled.dropna(subset=list(set(FEATURES) - set(optional_features)) + ["target", "target_date"])
    labeled = labeled.sort_values(["trade_date", "code"], kind="stable")
    dates = np.array(sorted(labeled["trade_date"].unique()))
    if len(labeled) < minimum_samples or len(dates) < 30:
        raise ValueError(
            f"有效训练样本不足：{len(labeled)} 条、{len(dates)} 个交易日；"
            f"至少需要 {minimum_samples} 条和 30 个交易日"
        )
    validation_index = max(1, int(len(dates) * 0.65))
    test_index = max(validation_index + 1, int(len(dates) * 0.90))
    if test_index >= len(dates):
        raise ValueError("历史交易日不足以划分训练、验证和测试集")
    validation_start = pd.Timestamp(dates[validation_index])
    test_start = pd.Timestamp(dates[test_index])
    train = labeled[(labeled.trade_date < validation_start) & (labeled.target_date < validation_start)]
    validation = labeled[
        (labeled.trade_date >= validation_start)
        & (labeled.trade_date < test_start)
        & (labeled.target_date < test_start)
    ]
    test = labeled[(labeled.trade_date >= test_start)]
    if min(len(train), len(validation), len(test)) < 50:
        raise ValueError("时间切分后某个数据集少于 50 条样本，无法可靠评估")
    feature_missingness = {
        "sample_count": int(len(frame)),
        "period": [
            frame.trade_date.min().date().isoformat(),
            frame.trade_date.max().date().isoformat(),
        ],
        "rates": {
            feature: float(frame[feature].isna().mean())
            for feature in FEATURES
        },
        "measurement": "before_required_feature_row_filter_and_optional_zero_fill",
    }
    mean = train[list(FEATURES)].mean()
    scale = train[list(FEATURES)].std().replace(0, 1).fillna(1)
    def matrix(part: pd.DataFrame) -> np.ndarray:
        normalized = ((part[list(FEATURES)] - mean) / scale).clip(-8, 8)
        return np.column_stack([np.ones(len(part)), normalized.to_numpy(dtype=float)])
    x_train = matrix(train)
    y_train = train["target"].to_numpy(dtype=float)
    if len(np.unique(y_train)) != 2:
        raise ValueError("训练集只有一个类别，无法训练上涨概率模型")
    weights = _fit_logistic(x_train, y_train)
    # Split by distinct trading dates (never by individual stock rows), and
    # purge calibration labels whose forward target reaches the evaluation
    # window. This prevents cross-sectional rows from the same date or
    # overlapping N-day targets leaking across the calibration boundary.
    validation_dates = np.array(sorted(validation["trade_date"].unique()))
    calibration_cut = max(1, int(len(validation_dates) * 0.55))
    calibration_eval_start = pd.Timestamp(validation_dates[calibration_cut])
    calibration_fit = validation[
        (validation["trade_date"] < calibration_eval_start)
        & (validation["target_date"] < calibration_eval_start)
    ]
    validation_eval = validation[
        (validation["trade_date"] >= calibration_eval_start)
        & (validation["target_date"] < test_start)
    ]
    if len(calibration_fit) >= 50 and len(validation_eval) >= 50:
        calibration_logits = matrix(calibration_fit) @ weights
        calibration_intercept, calibration_slope = _fit_platt_calibration(
            calibration_logits, calibration_fit["target"].to_numpy(dtype=float)
        )
    else:
        calibration_intercept, calibration_slope = 0.0, 1.0
        validation_eval = validation
    validation_logits = matrix(validation_eval) @ weights
    validation_probability = _sigmoid(
        calibration_intercept + calibration_slope * validation_logits
    )
    test_logits = matrix(test) @ weights
    test_probability = _sigmoid(calibration_intercept + calibration_slope * test_logits)
    validation_metrics = _metrics(
        validation_eval["target"].to_numpy(dtype=float), validation_probability,
    )
    test_metrics = _metrics(
        test["target"].to_numpy(dtype=float), test_probability,
    )
    return {
        "model_version": MODEL_VERSION,
        "algorithm": "L2-regularized logistic regression",
        "target": f"未来 {horizon} 个交易日收盘价高于当前收盘价",
        "horizon": horizon,
        "features": list(FEATURES),
        "feature_missingness": feature_missingness,
        "weights": weights.tolist(),
        "calibration": {"method": "platt", "intercept": calibration_intercept, "slope": calibration_slope},
        "means": mean.to_dict(),
        "scales": scale.to_dict(),
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "train_period": [train.trade_date.min().date().isoformat(), train.trade_date.max().date().isoformat()],
        "validation_period": [validation_eval.trade_date.min().date().isoformat(), validation_eval.trade_date.max().date().isoformat()],
        "calibration_period": [calibration_fit.trade_date.min().date().isoformat(), calibration_fit.trade_date.max().date().isoformat()] if len(calibration_fit) >= 50 and len(validation_eval) >= 50 else None,
        "calibration_target_end": calibration_fit["target_date"].max().date().isoformat() if len(calibration_fit) >= 50 and len(validation_eval) >= 50 else None,
        "validation_evaluation_start": validation_eval.trade_date.min().date().isoformat(),
        "test_period": [test.trade_date.min().date().isoformat(), test.trade_date.max().date().isoformat()],
        "validation_metrics": validation_metrics,
        "test_metrics": test_metrics,
        "sample_counts": {"train": len(train), "validation": len(validation), "calibration": len(calibration_fit) if len(calibration_fit) >= 50 and len(validation_eval) >= 50 else 0, "validation_evaluation": len(validation_eval), "test": len(test)},
        "probability_note": "使用较早验证子窗口进行 Platt 校准的研究概率估计；仍存在样本外误差，不代表收益保证，且未扣除交易成本。",
    }


def predict_candidates(
    bars: pd.DataFrame,
    model: dict[str, Any],
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Rank the latest available row per stock using a trained model."""
    if model.get("model_version") != MODEL_VERSION:
        raise ValueError("不支持的模型版本")
    if not 1 <= limit <= 500:
        raise ValueError("limit 必须为 1–500")
    frame = _feature_frame(bars, int(model["horizon"]))
    latest = frame.sort_values("trade_date").groupby("code", as_index=False).tail(1)
    optional_features = list(_OPTIONAL_FEATURES)
    latest[optional_features] = latest[optional_features].fillna(0)
    latest = latest.dropna(subset=list(set(FEATURES) - set(optional_features)))
    if latest.empty:
        return []
    means = pd.Series(model["means"], dtype=float)
    scales = pd.Series(model["scales"], dtype=float).replace(0, 1)
    normalized = ((latest[list(FEATURES)] - means) / scales).clip(-8, 8)
    feature_matrix = normalized.to_numpy(dtype=float)
    matrix = np.column_stack([np.ones(len(latest)), feature_matrix])
    weights = np.asarray(model["weights"], dtype=float)
    logits = matrix @ weights
    calibration = model.get("calibration") or {}
    intercept = float(calibration.get("intercept", 0.0))
    slope = float(calibration.get("slope", 1.0))
    probability = _sigmoid(intercept + slope * logits)
    feature_labels = _FEATURE_LABELS
    contributions = feature_matrix * weights[1:] * slope
    drivers = []
    for values in contributions:
        indexes = np.argsort(np.abs(values))[::-1][:3]
        drivers.append([
            {
                "feature": feature_labels.get(FEATURES[index], FEATURES[index]),
                "contribution": round(float(values[index]), 5),
                "direction": "提高模型上涨概率" if values[index] > 0 else "降低模型上涨概率" if values[index] < 0 else "影响较小",
            }
            for index in indexes
        ])
    latest = latest.copy()
    latest["up_probability"] = probability
    latest["risk_volatility_20d"] = latest["volatility_20d"]
    latest["drivers"] = drivers
    latest = latest.sort_values(["up_probability", "code"], ascending=[False, True])
    results = []
    for row in latest.head(limit).itertuples(index=False):
        results.append({
            "code": str(row.code),
            "trade_date": pd.Timestamp(row.trade_date).date().isoformat(),
            "up_probability": round(float(row.up_probability), 4),
            "risk_volatility_20d": round(float(row.risk_volatility_20d), 6),
            "risk_level": "高" if row.risk_volatility_20d >= 0.04 else "中" if row.risk_volatility_20d >= 0.025 else "相对较低",
            "drivers": row.drivers,
            "horizon": int(model["horizon"]),
        })
    return results
