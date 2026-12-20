"""Fail-closed, account-scoped stock-pool model lifecycle primitives."""
from __future__ import annotations
import hashlib, json, math
from pathlib import Path
from typing import Any, Mapping
from sqlalchemy import text
from sqlalchemy.orm import Session

MIN_CLOSED_TRADES = 30
MIN_FOLDS = 3
MAX_DRAWDOWN = 0.25
MIN_SHARPE = 0.5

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
    metrics = {k: _number(evaluation, k) for k in ("sharpe_ratio","max_drawdown","net_return","win_rate","profit_loss_ratio")}
    if metrics["sharpe_ratio"] < MIN_SHARPE or not 0 <= metrics["max_drawdown"] <= MAX_DRAWDOWN:
        raise ModelLifecycleError("Sharpe 或最大回撤未达到晋级门槛")
    if metrics["net_return"] <= 0 or not 0 <= metrics["win_rate"] <= 1 or metrics["profit_loss_ratio"] <= 0:
        raise ModelLifecycleError("净收益、胜率或盈亏比未达到晋级门槛")
    if evaluation.get("costs_included") is not True:
        raise ModelLifecycleError("评估必须计入佣金、税费和滑点")
    return {**dict(evaluation), **metrics, "closed_trades": closed_trades}

def evaluation_from_walk_forward(result: Mapping[str, Any], *, data_quality_passed: bool,
                                 point_in_time_fundamentals: bool, costs_included: bool) -> dict:
    """Convert the backtest engine's OOS result into explicit promotion evidence.

    Provenance booleans are supplied by the trusted server-side evaluator, never
    accepted from a client request. Missing folds or metrics fail closed.
    """
    if not isinstance(result, Mapping) or result.get("method") != "walk_forward":
        raise ModelLifecycleError("晋级评估必须来自 walk-forward 回测")
    if result.get("all_folds_successful") is not True:
        raise ModelLifecycleError("存在失败或缺失的样本外测试折次")
    folds = result.get("fold_count")
    if isinstance(folds, bool) or not isinstance(folds, int) or folds < MIN_FOLDS:
        raise ModelLifecycleError("样本外折数不足")
    if result.get("oos_compounded_return_complete") is not True:
        raise ModelLifecycleError("样本外复合收益不完整")
    trade_count = result.get("oos_closed_trade_count")
    summary = result.get("oos_fold_metric_summary")
    if not isinstance(summary, Mapping):
        raise ModelLifecycleError("缺少样本外跨折指标汇总")
    metrics = {}
    for name in ("sharpe_ratio", "max_drawdown", "profit_loss_ratio"):
        item = summary.get(name)
        if not isinstance(item, Mapping) or item.get("observations") != folds:
            raise ModelLifecycleError(f"样本外指标 {name} 覆盖折次不完整")
        metrics[name] = _number(item, "median") if False else item.get("median")
        if isinstance(metrics[name], bool) or not isinstance(metrics[name], (int, float)) or not math.isfinite(float(metrics[name])):
            raise ModelLifecycleError(f"样本外指标 {name} 缺失或非有限数值")
        metrics[name] = float(metrics[name])
    return {
        "evaluation_scope": "walk_forward_oos",
        "data_quality_passed": data_quality_passed is True,
        "point_in_time_fundamentals": point_in_time_fundamentals is True,
        "costs_included": costs_included is True,
        "fold_count": folds,
        "closed_trades": trade_count,
        "sharpe_ratio": metrics["sharpe_ratio"],
        "max_drawdown": metrics["max_drawdown"],
        "net_return": _number(summary.get("total_return", {}), "median"),
        "win_rate": _number(summary.get("win_rate", {}), "median"),
        "profit_loss_ratio": metrics["profit_loss_ratio"],
    }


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
    inserted = session.execute(text("""INSERT INTO ml_stock_pool_model_versions
      (owner_id,pool_id,horizon_days,model_version,artifact_path,artifact_sha256,evaluation_json,closed_trades,state)
      VALUES (:owner,:pool,:horizon,:version,:path,:sha,:evaluation,:trades,'candidate')"""), {
      "owner":str(owner_id),"pool":pool_id,"horizon":horizon_days,"version":model_version,
      "path":str(Path(artifact_path).resolve()),"sha":sha,
      "evaluation":json.dumps(checked,ensure_ascii=False,allow_nan=False),"trades":closed_trades})
    if inserted.lastrowid is None:\n        raise ModelLifecycleError("模型版本登记未返回数据库主键")\n    return int(inserted.lastrowid)

