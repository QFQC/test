"""Trusted adapter from walk-forward results to model-promotion evidence."""
from __future__ import annotations

import math
from typing import Any, Mapping

from ashare.ml.model_lifecycle import MIN_CLOSED_TRADES, MIN_FOLDS, ModelLifecycleError


def _median(summary: Mapping[str, Any], name: str, folds: int) -> float:
    item = summary.get(name)
    if not isinstance(item, Mapping) or item.get("observations") != folds:
        raise ModelLifecycleError(f"样本外指标 {name} 覆盖折次不完整")
    value = item.get("median")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ModelLifecycleError(f"样本外指标 {name} 缺失或非有限数值")
    return float(value)


def _maximum_fold_drawdown(result: Mapping[str, Any], folds: int) -> float:
    fold_rows = result.get("folds")
    if not isinstance(fold_rows, list) or len(fold_rows) != folds:
        raise ModelLifecycleError("样本外折次明细缺失，无法核验最差回撤")
    values = []
    for fold in fold_rows:
        if not isinstance(fold, Mapping) or fold.get("status") != "ok":
            raise ModelLifecycleError("样本外折次状态无效，无法核验最差回撤")
        metrics = fold.get("test_metrics")
        value = metrics.get("max_drawdown") if isinstance(metrics, Mapping) else None
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or not 0 <= float(value) <= 1):
            raise ModelLifecycleError("样本外折次最大回撤缺失或无效")
        values.append(float(value))
    return max(values)


def _positive_fold_ratio(result: Mapping[str, Any], folds: int) -> float:
    fold_rows = result.get("folds")
    if not isinstance(fold_rows, list) or len(fold_rows) != folds:
        raise ModelLifecycleError("样本外折次明细缺失，无法核验收益稳定性")
    positive = 0
    for fold in fold_rows:
        if not isinstance(fold, Mapping) or fold.get("status") != "ok":
            raise ModelLifecycleError("样本外折次状态无效，无法核验收益稳定性")
        metrics = fold.get("test_metrics")
        value = metrics.get("total_return") if isinstance(metrics, Mapping) else None
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or float(value) <= -1.0):
            raise ModelLifecycleError("样本外折次收益缺失或无效，无法核验收益稳定性")
        if float(value) > 0:
            positive += 1
    return positive / folds


def evaluation_from_walk_forward(
    result: Mapping[str, Any],
    *,
    data_quality_passed: bool,
    point_in_time_fundamentals: bool,
    costs_included: bool,
    pipeline_fingerprint: str,
    deployment_params: Mapping[str, Any] | None = None,
    deployment_policy: str | None = None,
) -> dict:
    """Convert server-produced OOS metrics into explicit promotion evidence.

    Provenance flags must be established by trusted server-side data inspection;
    never populate them from a client-submitted request.
    """
    if not isinstance(result, Mapping) or result.get("method") != "walk_forward":
        raise ModelLifecycleError("晋级评估必须来自 walk-forward 回测")
    if (result.get("data_quality_passed") is not True
            or result.get("point_in_time_fundamentals") is not True
            or data_quality_passed is not True
            or point_in_time_fundamentals is not True):
        raise ModelLifecycleError("walk-forward 全部样本外折次缺少可信行情质量或 PIT 财务数据证明")
    if (not isinstance(pipeline_fingerprint, str) or len(pipeline_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in pipeline_fingerprint)):
        raise ModelLifecycleError("缺少可信的模型训练流水线指纹")
    if result.get("all_folds_successful") is not True:
        raise ModelLifecycleError("存在失败或缺失的样本外测试折次")
    folds = result.get("fold_count")
    if isinstance(folds, bool) or not isinstance(folds, int) or folds < MIN_FOLDS:
        raise ModelLifecycleError("样本外折数不足")
    if result.get("oos_compounded_return_complete") is not True:
        raise ModelLifecycleError("样本外复合收益不完整")
    trades = result.get("oos_closed_trade_count")
    if isinstance(trades, bool) or not isinstance(trades, int) or trades < MIN_CLOSED_TRADES:
        raise ModelLifecycleError(f"样本外已平仓交易数不得少于 {MIN_CLOSED_TRADES}")
    summary = result.get("oos_fold_metric_summary")
    if not isinstance(summary, Mapping):
        raise ModelLifecycleError("缺少样本外跨折指标汇总")
    if deployment_params is not None:
        top_n = deployment_params.get("top_n") if isinstance(deployment_params, Mapping) else None
        threshold = deployment_params.get("min_probability") if isinstance(deployment_params, Mapping) else None
        if (isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 100
                or isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                or not math.isfinite(float(threshold)) or not 0 <= float(threshold) <= 1
                or not isinstance(deployment_policy, str) or not deployment_policy.strip()):
            raise ModelLifecycleError("部署参数或部署策略无效")
    compounded_return = result.get("oos_compounded_return")
    if (isinstance(compounded_return, bool)
            or not isinstance(compounded_return, (int, float))
            or not math.isfinite(float(compounded_return))
            or float(compounded_return) <= -1.0):
        raise ModelLifecycleError("样本外复合收益缺失或无效")
    return {
        "evaluation_scope": "walk_forward_oos",
        "pipeline_fingerprint": pipeline_fingerprint,
        "data_quality_passed": data_quality_passed is True,
        "point_in_time_fundamentals": point_in_time_fundamentals is True,
        "costs_included": costs_included is True,
        "fold_count": folds,
        "sharpe_ratio": _median(summary, "sharpe_ratio", folds),
        # Use the worst OOS fold for risk gating, not the median that can
        # hide a single catastrophic validation window.
        "max_drawdown": _maximum_fold_drawdown(result, folds),
        # Use the complete chronological OOS compounding, not a median fold
        # return that could mask a negative overall sequence.
        "net_return": float(compounded_return),
        "win_rate": _median(summary, "win_rate", folds),
        "profit_loss_ratio": _median(summary, "profit_loss_ratio", folds),
        # Require at least two thirds of chronological OOS folds to be profitable.
        "positive_fold_ratio": _positive_fold_ratio(result, folds),
        "closed_trades": trades,
        **({
            "deployment_params": dict(deployment_params),
            "deployment_policy": deployment_policy,
        } if deployment_params is not None else {}),
    }
