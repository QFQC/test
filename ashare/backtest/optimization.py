"""Deterministic grid search, holdout validation and walk-forward evaluation.

The optimizer delegates every trial to the existing backtest engine. It does
not access market data itself, mutate configuration files, or write to the DB.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import product
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
from numbers import Real
import statistics
from typing import Any, Mapping, Sequence

from .models import BacktestConfig, BacktestError

_OBJECTIVES = {
    "total_return",
    "annualized_return",
    "max_drawdown",
    "sharpe_ratio",
    "win_rate",
    "profit_loss_ratio",
}


def _validate_config(config: BacktestConfig) -> None:
    if not isinstance(config, BacktestConfig):
        raise TypeError("base_config 必须是 BacktestConfig")


def _normalize_space(parameter_space: Mapping[str, Sequence[Any]]) -> dict[str, list[Any]]:
    if not isinstance(parameter_space, Mapping) or not parameter_space:
        raise ValueError("parameter_space 必须是非空 mapping")
    normalized: dict[str, list[Any]] = {}
    for key, values in parameter_space.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("参数名必须是非空字符串")
        if isinstance(values, (str, bytes, Mapping)) or not isinstance(values, Sequence):
            raise ValueError(f"参数 {key!r} 的候选值必须是非空 list/tuple")
        candidates = list(values)
        if not candidates:
            raise ValueError(f"参数 {key!r} 的候选值不能为空")
        for value in candidates:
            if isinstance(value, Decimal):
                if not value.is_finite():
                    raise ValueError(f"参数 {key!r} 包含 NaN/Inf")
                raise ValueError(f"参数 {key!r} 的 Decimal 候选值不受支持，请使用 int/float")
            if isinstance(value, (dict, list, set, tuple, complex)):
                raise ValueError(f"参数 {key!r} 的候选值必须是实数或其他标量")
            if isinstance(value, Real):
                try:
                    finite = math.isfinite(float(value))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"参数 {key!r} 包含无效数值") from exc
                if not finite:
                    raise ValueError(f"参数 {key!r} 包含 NaN/Inf")
        normalized[key] = candidates
    return normalized


def _validate_search_options(objective: str, max_combinations: int,
                             min_closed_trades: int) -> None:
    if objective not in _OBJECTIVES:
        raise ValueError(f"objective 必须是以下之一：{sorted(_OBJECTIVES)}")
    if (not isinstance(max_combinations, int) or isinstance(max_combinations, bool)
            or not 1 <= max_combinations <= 5000):
        raise ValueError("max_combinations 必须是 1 到 5000 的整数")
    if (not isinstance(min_closed_trades, int) or isinstance(min_closed_trades, bool)
            or min_closed_trades < 0):
        raise ValueError("min_closed_trades 必须是非负整数")


def _closed_trade_count(result) -> int:
    return sum(1 for trade in result.trades if trade.get("pnl") is not None)


def _metric_snapshot(result) -> dict[str, Any]:
    return {
        "total_return": result.total_return,
        "annualized_return": result.annualized_return,
        "max_drawdown": result.max_drawdown,
        "sharpe_ratio": result.sharpe_ratio,
        "win_rate": result.win_rate,
        "profit_loss_ratio": result.profit_loss_ratio,
        "final_equity": result.final_equity,
        "closed_trade_count": _closed_trade_count(result),
        "fill_count": (result.metadata or {}).get("fill_count"),
        "input_fingerprint": (result.metadata or {}).get("input_fingerprint"),
        "data_fingerprint": (result.metadata or {}).get("data_fingerprint"),
    }


def _finite_metric(metrics: Mapping[str, Any], objective: str):
    value = metrics.get(objective)
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _persist_grid_state(path, identity, total_combinations, rows, data_fingerprint):
    if path is None:
        return
    payload = {"schema_version": 1, "identity": identity, "total_combinations": total_combinations,
               "results": list(rows), "data_fingerprint": data_fingerprint}
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _run_grid(base_config: BacktestConfig, parameter_space: Mapping[str, Sequence[Any]],
              *, objective: str, max_combinations: int,
              min_closed_trades: int, checkpoint_dir=None,
              resume: bool = False, checkpoint_every: int = 5) -> dict[str, Any]:
    _validate_config(base_config)
    space = _normalize_space(parameter_space)
    _validate_search_options(objective, max_combinations, min_closed_trades)
    names = list(space)
    count = math.prod(len(space[name]) for name in names)
    if count > max_combinations:
        raise ValueError(
            f"参数组合数 {count} 超过 max_combinations={max_combinations}；"
            "请缩小搜索空间或显式提高上限（最高 5000）"
        )

    from .engine import run_backtest

    checkpoint_root = Path(checkpoint_dir).expanduser().resolve() if checkpoint_dir is not None else None
    if isinstance(checkpoint_every, bool) or not isinstance(checkpoint_every, int) or checkpoint_every <= 0:
        raise ValueError("checkpoint_every 必须是正整数")
    rows = []
    expected_data_fingerprint = None
    inconsistent_data_inputs = False
    state_path = checkpoint_root / "grid-state.json" if checkpoint_root else None
    identity = None
    if checkpoint_root:
        checkpoint_root.mkdir(parents=True, exist_ok=True)
        from dataclasses import asdict
        from .checkpoint import fingerprint_payload
        identity = fingerprint_payload({"config": asdict(base_config), "parameter_space": space,
            "objective": objective, "max_combinations": max_combinations,
            "min_closed_trades": min_closed_trades})
        if state_path.exists():
            if not resume:
                raise BacktestError("优化检查点已存在；请显式启用 resume，或使用新的批次 ID")
            try:
                saved = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise BacktestError("优化检查点损坏或不可读取") from exc
            if (saved.get("schema_version") != 1 or saved.get("identity") != identity
                    or saved.get("total_combinations") != count):
                raise BacktestError("优化检查点与当前配置/参数空间不一致，拒绝续算")
            rows = saved.get("results")
            expected_data_fingerprint = saved.get("data_fingerprint")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise BacktestError("优化检查点试验结果格式无效")
            if any(row.get("status") == "input_changed" for row in rows):
                raise BacktestError("优化检查点已记录数据输入版本变化，拒绝继续比较试验")
            if expected_data_fingerprint is not None and (
                not isinstance(expected_data_fingerprint, str) or len(expected_data_fingerprint) != 64
            ):
                raise BacktestError("优化检查点数据指纹格式无效")
            completed = [row.get("trial") for row in rows]
            if len(completed) != len(set(completed)) or any(isinstance(value, bool) or
                not isinstance(value, int) or not 1 <= value <= count for value in completed):
                raise BacktestError("优化检查点包含重复或无效试验编号")
            allowed_statuses = {"ok", "failed", "interrupted", "filtered_min_trades", "invalid_objective"}
            combinations = list(product(*(space[name] for name in names)))
            for row in rows:
                expected_params = dict(zip(names, combinations[row["trial"] - 1]))
                if row.get("params") != expected_params or row.get("status") not in allowed_statuses:
                    raise BacktestError("优化检查点试验参数或状态与参数空间不一致")
                row_fingerprint = row.get("data_fingerprint")
                if row.get("status") in {"ok", "filtered_min_trades", "invalid_objective"}:
                    if (not isinstance(row_fingerprint, str) or len(row_fingerprint) != 64
                            or row_fingerprint != expected_data_fingerprint):
                        raise BacktestError("优化检查点试验数据指纹不一致")
        elif resume:
            raise BacktestError("找不到可恢复的优化检查点")
        else:
            _persist_grid_state(state_path, identity, count, rows, expected_data_fingerprint)
    elif resume:
        raise ValueError("resume=True 时必须提供 checkpoint_dir")

    completed_trials = {row["trial"] for row in rows if row.get("status") != "interrupted"}
    for index, values in enumerate(product(*(space[name] for name in names)), start=1):
        if index in completed_trials:
            continue
        params = dict(base_config.strategy_params or {})
        params.update(dict(zip(names, values)))
        row: dict[str, Any] = {"trial": index, "params": dict(zip(names, values)), "status": "failed"}
        try:
            trial_config = replace(base_config, strategy_params=params)
            trial_checkpoint = checkpoint_root / f"trial-{index:05d}.checkpoint.json" if checkpoint_root else None
            trial_run_id = ("opt-" + hashlib.sha256(f"{identity}:{index}".encode("utf-8")).hexdigest()[:24]) if checkpoint_root else None
            if checkpoint_root:
                result = run_backtest(
                    trial_config, checkpoint_path=trial_checkpoint,
                    resume_from=trial_checkpoint if trial_checkpoint.exists() else None,
                    checkpoint_every=checkpoint_every, run_id=trial_run_id,
                )
            else:
                result = run_backtest(trial_config)
            metrics = _metric_snapshot(result)
            trial_data_fingerprint = metrics.get("data_fingerprint")
            if not isinstance(trial_data_fingerprint, str) or len(trial_data_fingerprint) != 64:
                raise BacktestError("优化试验缺少有效 data_fingerprint，无法确认各试验使用相同数据")
            if expected_data_fingerprint is None:
                expected_data_fingerprint = trial_data_fingerprint
            elif trial_data_fingerprint != expected_data_fingerprint:
                inconsistent_data_inputs = True
                row.update(metrics)
                row["status"] = "input_changed"
                row["error"] = "优化过程中行情或外部数据输入发生变化；拒绝比较不同数据版本的试验结果"
                rows.append(row)
                _persist_grid_state(state_path, identity, count, rows, expected_data_fingerprint)
                break
            score = _finite_metric(metrics, objective)
            row.update(metrics)
            row["score"] = score
            if metrics["closed_trade_count"] < min_closed_trades:
                row["status"] = "filtered_min_trades"
                row["error"] = f"closed_trade_count={metrics['closed_trade_count']} 小于 min_closed_trades={min_closed_trades}"
            elif score is None:
                row["status"] = "invalid_objective"
                row["error"] = f"目标指标 {objective} 缺失或非有限值"
            else:
                row["status"] = "ok"
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            if trial_checkpoint is not None and trial_checkpoint.is_file():
                row["status"] = "interrupted"
        rows = [saved_row for saved_row in rows if saved_row.get("trial") != index]
        rows.append(row)
        _persist_grid_state(state_path, identity, count, rows, expected_data_fingerprint)
    if inconsistent_data_inputs:
        raise BacktestError(
            "参数优化期间检测到数据输入版本变化，已停止搜索；"
            "请固定行情数据库及外部 CSV 后重新运行"
        )

    successful = [row for row in rows if row["status"] == "ok"]
    successful.sort(
        key=lambda row: (
            row["score"],
            _finite_metric(row, "sharpe_ratio")
            if _finite_metric(row, "sharpe_ratio") is not None else -math.inf,
            _finite_metric(row, "annualized_return")
            if _finite_metric(row, "annualized_return") is not None else -math.inf,
            _finite_metric(row, "max_drawdown")
            if _finite_metric(row, "max_drawdown") is not None else -math.inf,
            -row["trial"],
        ),
        reverse=True,
    )
    best = successful[0] if successful else None
    return {
        "method": "grid_search",
        "objective": objective,
        "data_fingerprint": expected_data_fingerprint,
        "parameter_space": space,
        "total_combinations": count,
        "successful_runs": len(successful),
        "failed_or_filtered_runs": len(rows) - len(successful),
        "best_params": None if best is None else best["params"],
        "best_metrics": None if best is None else {
            key: value for key, value in best.items()
            if key not in {"trial", "params", "status", "error", "score"}
        },
        "best_score": None if best is None else best["score"],
        "results": rows,
        "selection_note": (
            "按目标指标降序；并列时依次参考 Sharpe、年化收益、最大回撤，"
            "最后保持参数组合先后顺序。历史最优不代表未来收益。"
        ),
    }


def optimize_parameters(base_config: BacktestConfig,
                        parameter_space: Mapping[str, Sequence[Any]], *,
                        objective: str = "sharpe_ratio",
                        max_combinations: int = 100,
                        min_closed_trades: int = 0, checkpoint_dir=None,
                        resume: bool = False, checkpoint_every: int = 5) -> dict[str, Any]:
    """Run deterministic grid search, optionally persisting resumable trial checkpoints."""
    return _run_grid(
        base_config, parameter_space, objective=objective,
        max_combinations=max_combinations,
        min_closed_trades=min_closed_trades,
        checkpoint_dir=checkpoint_dir, resume=resume, checkpoint_every=checkpoint_every,
    )


def _persist_json_state(path, payload):
    """Atomically persist one optimization stage state."""
    if path is None:
        return
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def optimize_with_holdout(base_config: BacktestConfig,
                          parameter_space: Mapping[str, Sequence[Any]], *,
                          train_end: date,
                          objective: str = "sharpe_ratio",
                          max_combinations: int = 100,
                          min_closed_trades: int = 0, checkpoint_dir=None,
                          resume: bool = False, checkpoint_every: int = 5) -> dict[str, Any]:
    """Select parameters in-sample and resume the single untouched OOS test safely."""
    _validate_config(base_config)
    if type(train_end) is not date:
        raise TypeError("train_end 必须是 datetime.date，不能是 datetime")
    if not base_config.start_date < train_end < base_config.end_date:
        raise ValueError("train_end 必须严格位于 base_config 的起止日期之间")
    from dataclasses import asdict
    from .checkpoint import fingerprint_payload
    root = Path(checkpoint_dir).expanduser().resolve() if checkpoint_dir is not None else None
    if resume and root is None:
        raise ValueError("resume=True 时必须提供 checkpoint_dir")
    if root is not None:
        root.mkdir(parents=True, exist_ok=True)
    state_path = root / "holdout-state.json" if root else None
    train_dir = root / "train" if root else None
    test_checkpoint = root / "holdout-test.checkpoint.json" if root else None
    test_run_id = ("holdout-" + fingerprint_payload({
        "config": asdict(base_config), "parameter_space": _normalize_space(parameter_space),
        "train_end": train_end.isoformat(), "objective": objective,
        "max_combinations": max_combinations, "min_closed_trades": min_closed_trades,
    })[:24]) if root else None
    identity = fingerprint_payload({
        "config": asdict(base_config), "parameter_space": _normalize_space(parameter_space),
        "train_end": train_end.isoformat(), "objective": objective,
        "max_combinations": max_combinations, "min_closed_trades": min_closed_trades,
    })
    saved = None
    if state_path is not None and state_path.exists():
        if not resume:
            raise BacktestError("Holdout 检查点已存在；请显式启用 resume，或使用新的批次 ID")
        try:
            saved = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BacktestError("Holdout 检查点损坏或不可读取") from exc
        if saved.get("schema_version") != 1 or saved.get("identity") != identity:
            raise BacktestError("Holdout 检查点与当前配置/参数空间不一致，拒绝续算")
        if saved.get("result") is not None:
            return saved["result"]
    elif resume and train_dir is not None and (train_dir / "grid-state.json").exists():
        saved = {"schema_version": 1, "identity": identity, "train_result": None, "result": None}
    elif resume:
        raise BacktestError("找不到可恢复的 Holdout 检查点")

    train_result = saved.get("train_result") if saved else None
    if train_result is None:
        train_config = replace(base_config, end_date=train_end)
        search = _run_grid(
            train_config, parameter_space, objective=objective,
            max_combinations=max_combinations, min_closed_trades=min_closed_trades,
            checkpoint_dir=train_dir, resume=bool(resume and train_dir is not None
                and (train_dir / "grid-state.json").exists()),
            checkpoint_every=checkpoint_every,
        )
        if search["best_params"] is None:
            raise BacktestError("样本内没有可用参数组合，无法进行样本外验证")
        train_result = search
        _persist_json_state(state_path, {
            "schema_version": 1, "identity": identity,
            "train_result": train_result, "result": None,
        })

    from .engine import run_backtest
    test_start = train_end + timedelta(days=1)
    test_config = replace(
        base_config, start_date=test_start,
        strategy_params={**(base_config.strategy_params or {}), **train_result["best_params"]},
    )
    test_result = run_backtest(
        test_config,
        **({
            "checkpoint_path": test_checkpoint,
            "resume_from": test_checkpoint if test_checkpoint.exists() else None,
            "checkpoint_every": checkpoint_every,
            "run_id": test_run_id,
        } if root is not None else {}),
    )
    test_metrics = _metric_snapshot(test_result)
    result = {
        "method": "holdout",
        "objective": objective,
        "train_period": [base_config.start_date.isoformat(), train_end.isoformat()],
        "test_period": [test_start.isoformat(), base_config.end_date.isoformat()],
        "optimization": train_result,
        "selected_params": train_result["best_params"],
        "train_metrics": train_result["best_metrics"],
        "test_metrics": test_metrics,
        "generalization_gap": {
            key: (train_result["best_metrics"].get(key) - test_metrics.get(key)
                  if train_result["best_metrics"].get(key) is not None and test_metrics.get(key) is not None
                  else None)
            for key in ("total_return", "annualized_return", "sharpe_ratio", "max_drawdown")
        },
        "warning": "样本外区间只使用样本内选出的参数运行一次；单次划分仍可能受市场阶段影响。",
    }
    _persist_json_state(state_path, {
        "schema_version": 1, "identity": identity,
        "train_result": train_result, "result": result,
    })
    return result


def _positive_days(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} 必须是正整数（自然日）")


def walk_forward_validation(base_config: BacktestConfig,
                             parameter_space: Mapping[str, Sequence[Any]], *,
                             train_window_days: int = 504,
                             test_window_days: int = 63,
                             step_days: int | None = None,
                             objective: str = "sharpe_ratio",
                             max_combinations: int = 100,
                             min_closed_trades: int = 0, checkpoint_dir=None,
                             resume: bool = False, checkpoint_every: int = 5) -> dict[str, Any]:
    """Run rolling walk-forward folds with durable per-fold and per-stage resume."""
    _validate_config(base_config)
    _positive_days("train_window_days", train_window_days)
    _positive_days("test_window_days", test_window_days)
    if step_days is None:
        step_days = test_window_days
    _positive_days("step_days", step_days)
    if step_days < test_window_days:
        raise ValueError("step_days 不得小于 test_window_days，避免样本外区间重叠")
    _validate_search_options(objective, max_combinations, min_closed_trades)
    space = _normalize_space(parameter_space)
    from dataclasses import asdict
    from .checkpoint import fingerprint_payload

    windows = []
    train_start = base_config.start_date
    while True:
        train_end = train_start + timedelta(days=train_window_days - 1)
        test_start = train_end + timedelta(days=1)
        test_end = test_start + timedelta(days=test_window_days - 1)
        if test_end > base_config.end_date:
            break
        windows.append((train_start, train_end, test_start, test_end))
        train_start += timedelta(days=step_days)
    if not windows:
        raise ValueError("日期范围不足以形成一个完整的训练窗口和样本外窗口")

    root = Path(checkpoint_dir).expanduser().resolve() if checkpoint_dir is not None else None
    if resume and root is None:
        raise ValueError("resume=True 时必须提供 checkpoint_dir")
    if root is not None:
        root.mkdir(parents=True, exist_ok=True)
    state_path = root / "walk-forward-state.json" if root else None
    identity = fingerprint_payload({
        "config": asdict(base_config), "parameter_space": space,
        "train_window_days": train_window_days, "test_window_days": test_window_days,
        "step_days": step_days, "objective": objective,
        "max_combinations": max_combinations, "min_closed_trades": min_closed_trades,
    })
    saved = None
    if state_path is not None and state_path.exists():
        if not resume:
            raise BacktestError("Walk-forward 检查点已存在；请显式启用 resume，或使用新的批次 ID")
        try:
            saved = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BacktestError("Walk-forward 检查点损坏或不可读取") from exc
        if saved.get("schema_version") != 1 or saved.get("identity") != identity:
            raise BacktestError("Walk-forward 检查点与当前配置/窗口参数不一致，拒绝续算")
        if saved.get("result") is not None:
            return saved["result"]
    elif resume:
        raise BacktestError("找不到可恢复的 Walk-forward 检查点")

    folds = saved.get("folds", []) if saved else []
    if not isinstance(folds, list) or len(folds) > len(windows):
        raise BacktestError("Walk-forward 检查点折叠结果格式无效")
    for index, existing in enumerate(folds):
        train_start, train_end, test_start, test_end = windows[index]
        expected = {
            "fold": index + 1,
            "train_period": [train_start.isoformat(), train_end.isoformat()],
            "test_period": [test_start.isoformat(), test_end.isoformat()],
        }
        if (not isinstance(existing, dict)
                or any(existing.get(key) != value for key, value in expected.items())
                or existing.get("status") not in {"running", "ok", "failed"}):
            raise BacktestError("Walk-forward 检查点包含无效折次或窗口")
        if existing.get("status") == "running" and existing.get("phase") not in {"training", "testing"}:
            raise BacktestError("Walk-forward 检查点阶段无效")

    def persist(current_folds, final_result=None):
        _persist_json_state(state_path, {
            "schema_version": 1, "identity": identity,
            "folds": current_folds, "result": final_result,
        })

    from .engine import run_backtest
    for index, (train_start, train_end, test_start, test_end) in enumerate(windows):
        if index < len(folds) and folds[index].get("status") in {"ok", "failed"}:
            continue
        if index < len(folds):
            fold = folds[index]
        else:
            fold = {
                "fold": index + 1,
                "train_period": [train_start.isoformat(), train_end.isoformat()],
                "test_period": [test_start.isoformat(), test_end.isoformat()],
                "status": "running",
                "phase": "training",
            }
            folds.append(fold)
            persist(folds)

        if fold.get("optimization") is None:
            train_config = replace(base_config, start_date=train_start, end_date=train_end)
            fold_dir = root / f"fold-{index + 1:03d}" if root else None
            search = _run_grid(
                train_config, space, objective=objective,
                max_combinations=max_combinations, min_closed_trades=min_closed_trades,
                checkpoint_dir=(fold_dir / "train") if fold_dir else None,
                resume=bool(resume and fold_dir and (fold_dir / "train" / "grid-state.json").exists()),
                checkpoint_every=checkpoint_every,
            )
            fold["optimization"] = search
            if search["best_params"] is None:
                fold["status"] = "failed"
                fold["phase"] = "complete"
                fold["error"] = "样本内没有可用参数组合"
                persist(folds)
                continue
            fold["phase"] = "testing"
            persist(folds)

        fold_dir = root / f"fold-{index + 1:03d}" if root else None
        test_checkpoint = fold_dir / "test.checkpoint.json" if fold_dir else None
        test_config = replace(
            base_config, start_date=test_start, end_date=test_end,
            strategy_params={**(base_config.strategy_params or {}), **fold["optimization"]["best_params"]},
        )
        test_result = run_backtest(
            test_config,
            **({
                "checkpoint_path": test_checkpoint,
                "resume_from": test_checkpoint if test_checkpoint.exists() else None,
                "checkpoint_every": checkpoint_every,
                "run_id": "wf-" + fingerprint_payload({"identity": identity, "fold": index + 1})[:24],
            } if fold_dir else {}),
        )
        fold["status"] = "ok"
        fold["phase"] = "complete"
        fold["selected_params"] = fold["optimization"]["best_params"]
        fold["train_metrics"] = fold["optimization"]["best_metrics"]
        fold["test_metrics"] = _metric_snapshot(test_result)
        persist(folds)

    valid = [fold for fold in folds if fold.get("status") == "ok"]
    if not valid:
        raise BacktestError("Walk-forward 所有窗口均失败，无法汇总样本外表现")

    metric_names = ("total_return", "annualized_return", "max_drawdown", "sharpe_ratio", "win_rate")
    summary = {}
    for name in metric_names:
        values = [float(f["test_metrics"][name]) for f in valid
                  if f["test_metrics"].get(name) is not None
                  and math.isfinite(float(f["test_metrics"][name]))]
        summary[name] = {
            "mean": statistics.mean(values) if values else None,
            "median": statistics.median(values) if values else None,
            "observations": len(values),
        }
    compounded = 1.0
    compoundable = len(valid) == len(folds) == len(windows)
    if compoundable:
        for previous, current in zip(valid, valid[1:]):
            previous_end = date.fromisoformat(previous["test_period"][1])
            current_start = date.fromisoformat(current["test_period"][0])
            if current_start != previous_end + timedelta(days=1):
                compoundable = False
                break
    for fold in valid:
        value = fold["test_metrics"].get("total_return")
        if value is None or isinstance(value, bool):
            compoundable = False
            continue
        try:
            numeric_return = float(value)
        except (TypeError, ValueError, OverflowError):
            compoundable = False
            continue
        if not math.isfinite(numeric_return) or numeric_return <= -1.0:
            compoundable = False
            continue
        compounded *= 1.0 + numeric_return
    result = {
        "method": "walk_forward",
        "objective": objective,
        "train_window_days": train_window_days,
        "test_window_days": test_window_days,
        "step_days": step_days,
        "fold_count": len(folds),
        "successful_folds": len(valid),
        "failed_folds": len(folds) - len(valid),
        "oos_compounded_return": compounded - 1.0 if compoundable else None,
        "oos_compounded_return_complete": compoundable,
        "oos_fold_metric_summary": summary,
        "folds": folds,
        "warning": (
            "窗口长度按自然日计算，回测引擎按数据库交易日历执行；"
            "各窗口独立重置初始资金，复合收益仅用于顺序拼接各折样本外收益，"
            "未模拟跨折持仓连续性；若任一折失败或总收益无效，则不报告复合收益。"
        ),
    }
    persist(folds, result)
    return result

def _validate_config(config: BacktestConfig) -> None:
    if not isinstance(config, BacktestConfig):
        raise TypeError("base_config 必须是 BacktestConfig")


def _normalize_space(parameter_space: Mapping[str, Sequence[Any]]) -> dict[str, list[Any]]:
    if not isinstance(parameter_space, Mapping) or not parameter_space:
        raise ValueError("parameter_space 必须是非空 mapping")
    normalized: dict[str, list[Any]] = {}
    for key, values in parameter_space.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("参数名必须是非空字符串")
        if isinstance(values, (str, bytes, Mapping)) or not isinstance(values, Sequence):
            raise ValueError(f"参数 {key!r} 的候选值必须是非空 list/tuple")
        candidates = list(values)
        if not candidates:
            raise ValueError(f"参数 {key!r} 的候选值不能为空")
        for value in candidates:
            if isinstance(value, Decimal):
                if not value.is_finite():
                    raise ValueError(f"参数 {key!r} 包含 NaN/Inf")
                raise ValueError(f"参数 {key!r} 的 Decimal 候选值不受支持，请使用 int/float")
            if isinstance(value, (dict, list, set, tuple, complex)):
                raise ValueError(f"参数 {key!r} 的候选值必须是实数或其他标量")
            if isinstance(value, Real):
                try:
                    finite = math.isfinite(float(value))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"参数 {key!r} 包含无效数值") from exc
                if not finite:
                    raise ValueError(f"参数 {key!r} 包含 NaN/Inf")
        normalized[key] = candidates
    return normalized


def _validate_search_options(objective: str, max_combinations: int,
                             min_closed_trades: int) -> None:
    if objective not in _OBJECTIVES:
        raise ValueError(f"objective 必须是以下之一：{sorted(_OBJECTIVES)}")
    if (not isinstance(max_combinations, int) or isinstance(max_combinations, bool)
            or not 1 <= max_combinations <= 5000):
        raise ValueError("max_combinations 必须是 1 到 5000 的整数")
    if (not isinstance(min_closed_trades, int) or isinstance(min_closed_trades, bool)
            or min_closed_trades < 0):
        raise ValueError("min_closed_trades 必须是非负整数")


def _closed_trade_count(result) -> int:
    return sum(1 for trade in result.trades if trade.get("pnl") is not None)


def _metric_snapshot(result) -> dict[str, Any]:
    return {
        "total_return": result.total_return,
        "annualized_return": result.annualized_return,
        "max_drawdown": result.max_drawdown,
        "sharpe_ratio": result.sharpe_ratio,
        "win_rate": result.win_rate,
        "profit_loss_ratio": result.profit_loss_ratio,
        "final_equity": result.final_equity,
        "closed_trade_count": _closed_trade_count(result),
        "fill_count": (result.metadata or {}).get("fill_count"),
        "input_fingerprint": (result.metadata or {}).get("input_fingerprint"),
        "data_fingerprint": (result.metadata or {}).get("data_fingerprint"),
    }


def _finite_metric(metrics: Mapping[str, Any], objective: str):
    value = metrics.get(objective)
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _persist_grid_state(path, identity, total_combinations, rows, data_fingerprint):
    if path is None:
        return
    payload = {"schema_version": 1, "identity": identity, "total_combinations": total_combinations,
               "results": list(rows), "data_fingerprint": data_fingerprint}
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _run_grid(base_config: BacktestConfig, parameter_space: Mapping[str, Sequence[Any]],
              *, objective: str, max_combinations: int,
              min_closed_trades: int, checkpoint_dir=None,
              resume: bool = False, checkpoint_every: int = 5) -> dict[str, Any]:
    _validate_config(base_config)
    space = _normalize_space(parameter_space)
    _validate_search_options(objective, max_combinations, min_closed_trades)
    names = list(space)
    count = math.prod(len(space[name]) for name in names)
    if count > max_combinations:
        raise ValueError(
            f"参数组合数 {count} 超过 max_combinations={max_combinations}；"
            "请缩小搜索空间或显式提高上限（最高 5000）"
        )

    from .engine import run_backtest

    checkpoint_root = Path(checkpoint_dir).expanduser().resolve() if checkpoint_dir is not None else None
    if isinstance(checkpoint_every, bool) or not isinstance(checkpoint_every, int) or checkpoint_every <= 0:
        raise ValueError("checkpoint_every 必须是正整数")
    rows = []
    expected_data_fingerprint = None
    inconsistent_data_inputs = False
    state_path = checkpoint_root / "grid-state.json" if checkpoint_root else None
    identity = None
    if checkpoint_root:
        checkpoint_root.mkdir(parents=True, exist_ok=True)
        from dataclasses import asdict
        from .checkpoint import fingerprint_payload
        identity = fingerprint_payload({"config": asdict(base_config), "parameter_space": space,
            "objective": objective, "max_combinations": max_combinations,
            "min_closed_trades": min_closed_trades})
        if state_path.exists():
            if not resume:
                raise BacktestError("优化检查点已存在；请显式启用 resume，或使用新的批次 ID")
            try:
                saved = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise BacktestError("优化检查点损坏或不可读取") from exc
            if (saved.get("schema_version") != 1 or saved.get("identity") != identity
                    or saved.get("total_combinations") != count):
                raise BacktestError("优化检查点与当前配置/参数空间不一致，拒绝续算")
            rows = saved.get("results")
            expected_data_fingerprint = saved.get("data_fingerprint")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise BacktestError("优化检查点试验结果格式无效")
            if any(row.get("status") == "input_changed" for row in rows):
                raise BacktestError("优化检查点已记录数据输入版本变化，拒绝继续比较试验")
            if expected_data_fingerprint is not None and (
                not isinstance(expected_data_fingerprint, str) or len(expected_data_fingerprint) != 64
            ):
                raise BacktestError("优化检查点数据指纹格式无效")
            completed = [row.get("trial") for row in rows]
            if len(completed) != len(set(completed)) or any(isinstance(value, bool) or
                not isinstance(value, int) or not 1 <= value <= count for value in completed):
                raise BacktestError("优化检查点包含重复或无效试验编号")
            allowed_statuses = {"ok", "failed", "interrupted", "filtered_min_trades", "invalid_objective"}
            combinations = list(product(*(space[name] for name in names)))
            for row in rows:
                expected_params = dict(zip(names, combinations[row["trial"] - 1]))
                if row.get("params") != expected_params or row.get("status") not in allowed_statuses:
                    raise BacktestError("优化检查点试验参数或状态与参数空间不一致")
                row_fingerprint = row.get("data_fingerprint")
                if row.get("status") in {"ok", "filtered_min_trades", "invalid_objective"}:
                    if (not isinstance(row_fingerprint, str) or len(row_fingerprint) != 64
                            or row_fingerprint != expected_data_fingerprint):
                        raise BacktestError("优化检查点试验数据指纹不一致")
        elif resume:
            raise BacktestError("找不到可恢复的优化检查点")
        else:
            _persist_grid_state(state_path, identity, count, rows, expected_data_fingerprint)
    elif resume:
        raise ValueError("resume=True 时必须提供 checkpoint_dir")

    completed_trials = {row["trial"] for row in rows if row.get("status") != "interrupted"}
    for index, values in enumerate(product(*(space[name] for name in names)), start=1):
        if index in completed_trials:
            continue
        params = dict(base_config.strategy_params or {})
        params.update(dict(zip(names, values)))
        row: dict[str, Any] = {"trial": index, "params": dict(zip(names, values)), "status": "failed"}
        try:
            trial_config = replace(base_config, strategy_params=params)
            trial_checkpoint = checkpoint_root / f"trial-{index:05d}.checkpoint.json" if checkpoint_root else None
            trial_run_id = ("opt-" + hashlib.sha256(f"{identity}:{index}".encode("utf-8")).hexdigest()[:24]) if checkpoint_root else None
            if checkpoint_root:
                result = run_backtest(
                    trial_config, checkpoint_path=trial_checkpoint,
                    resume_from=trial_checkpoint if trial_checkpoint.exists() else None,
                    checkpoint_every=checkpoint_every, run_id=trial_run_id,
                )
            else:
                result = run_backtest(trial_config)
            metrics = _metric_snapshot(result)
            trial_data_fingerprint = metrics.get("data_fingerprint")
            if not isinstance(trial_data_fingerprint, str) or len(trial_data_fingerprint) != 64:
                raise BacktestError("优化试验缺少有效 data_fingerprint，无法确认各试验使用相同数据")
            if expected_data_fingerprint is None:
                expected_data_fingerprint = trial_data_fingerprint
            elif trial_data_fingerprint != expected_data_fingerprint:
                inconsistent_data_inputs = True
                row.update(metrics)
                row["status"] = "input_changed"
                row["error"] = "优化过程中行情或外部数据输入发生变化；拒绝比较不同数据版本的试验结果"
                rows.append(row)
                _persist_grid_state(state_path, identity, count, rows, expected_data_fingerprint)
                break
            score = _finite_metric(metrics, objective)
            row.update(metrics)
            row["score"] = score
            if metrics["closed_trade_count"] < min_closed_trades:
                row["status"] = "filtered_min_trades"
                row["error"] = f"closed_trade_count={metrics['closed_trade_count']} 小于 min_closed_trades={min_closed_trades}"
            elif score is None:
                row["status"] = "invalid_objective"
                row["error"] = f"目标指标 {objective} 缺失或非有限值"
            else:
                row["status"] = "ok"
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            if trial_checkpoint is not None and trial_checkpoint.is_file():
                row["status"] = "interrupted"
        rows = [saved_row for saved_row in rows if saved_row.get("trial") != index]
        rows.append(row)
        _persist_grid_state(state_path, identity, count, rows, expected_data_fingerprint)
    if inconsistent_data_inputs:
        raise BacktestError(
            "参数优化期间检测到数据输入版本变化，已停止搜索；"
            "请固定行情数据库及外部 CSV 后重新运行"
        )

    successful = [row for row in rows if row["status"] == "ok"]
    successful.sort(
        key=lambda row: (
            row["score"],
            _finite_metric(row, "sharpe_ratio")
            if _finite_metric(row, "sharpe_ratio") is not None else -math.inf,
            _finite_metric(row, "annualized_return")
            if _finite_metric(row, "annualized_return") is not None else -math.inf,
            _finite_metric(row, "max_drawdown")
            if _finite_metric(row, "max_drawdown") is not None else -math.inf,
            -row["trial"],
        ),
        reverse=True,
    )
    best = successful[0] if successful else None
    return {
        "method": "grid_search",
        "objective": objective,
        "data_fingerprint": expected_data_fingerprint,
        "parameter_space": space,
        "total_combinations": count,
        "successful_runs": len(successful),
        "failed_or_filtered_runs": len(rows) - len(successful),
        "best_params": None if best is None else best["params"],
        "best_metrics": None if best is None else {
            key: value for key, value in best.items()
            if key not in {"trial", "params", "status", "error", "score"}
        },
        "best_score": None if best is None else best["score"],
        "results": rows,
        "selection_note": (
            "按目标指标降序；并列时依次参考 Sharpe、年化收益、最大回撤，"
            "最后保持参数组合先后顺序。历史最优不代表未来收益。"
        ),
    }


def optimize_parameters(base_config: BacktestConfig,
                        parameter_space: Mapping[str, Sequence[Any]], *,
                        objective: str = "sharpe_ratio",
                        max_combinations: int = 100,
                        min_closed_trades: int = 0, checkpoint_dir=None,
                        resume: bool = False, checkpoint_every: int = 5) -> dict[str, Any]:
    """Run deterministic grid search, optionally persisting resumable trial checkpoints."""
    return _run_grid(
        base_config, parameter_space, objective=objective,
        max_combinations=max_combinations,
        min_closed_trades=min_closed_trades,
        checkpoint_dir=checkpoint_dir, resume=resume, checkpoint_every=checkpoint_every,
    )


def _persist_json_state(path, payload):
    """Atomically persist one optimization stage state."""
    if path is None:
        return
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def optimize_with_holdout(base_config: BacktestConfig,
                          parameter_space: Mapping[str, Sequence[Any]], *,
                          train_end: date,
                          objective: str = "sharpe_ratio",
                          max_combinations: int = 100,
                          min_closed_trades: int = 0, checkpoint_dir=None,
                          resume: bool = False, checkpoint_every: int = 5) -> dict[str, Any]:
    """Select parameters in-sample and resume the single untouched OOS test safely."""
    _validate_config(base_config)
    if type(train_end) is not date:
        raise TypeError("train_end 必须是 datetime.date，不能是 datetime")
    if not base_config.start_date < train_end < base_config.end_date:
        raise ValueError("train_end 必须严格位于 base_config 的起止日期之间")
    from dataclasses import asdict
    from .checkpoint import fingerprint_payload
    root = Path(checkpoint_dir).expanduser().resolve() if checkpoint_dir is not None else None
    if resume and root is None:
        raise ValueError("resume=True 时必须提供 checkpoint_dir")
    if root is not None:
        root.mkdir(parents=True, exist_ok=True)
    state_path = root / "holdout-state.json" if root else None
    train_dir = root / "train" if root else None
    test_checkpoint = root / "holdout-test.checkpoint.json" if root else None
    test_run_id = ("holdout-" + fingerprint_payload({
        "config": asdict(base_config), "parameter_space": _normalize_space(parameter_space),
        "train_end": train_end.isoformat(), "objective": objective,
        "max_combinations": max_combinations, "min_closed_trades": min_closed_trades,
    })[:24]) if root else None
    identity = fingerprint_payload({
        "config": asdict(base_config), "parameter_space": _normalize_space(parameter_space),
        "train_end": train_end.isoformat(), "objective": objective,
        "max_combinations": max_combinations, "min_closed_trades": min_closed_trades,
    })
    saved = None
    if state_path is not None and state_path.exists():
        if not resume:
            raise BacktestError("Holdout 检查点已存在；请显式启用 resume，或使用新的批次 ID")
        try:
            saved = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BacktestError("Holdout 检查点损坏或不可读取") from exc
        if saved.get("schema_version") != 1 or saved.get("identity") != identity:
            raise BacktestError("Holdout 检查点与当前配置/参数空间不一致，拒绝续算")
        if saved.get("result") is not None:
            return saved["result"]
    elif resume and train_dir is not None and (train_dir / "grid-state.json").exists():
        saved = {"schema_version": 1, "identity": identity, "train_result": None, "result": None}
    elif resume:
        raise BacktestError("找不到可恢复的 Holdout 检查点")

    train_result = saved.get("train_result") if saved else None
    if train_result is None:
        train_config = replace(base_config, end_date=train_end)
        search = _run_grid(
            train_config, parameter_space, objective=objective,
            max_combinations=max_combinations, min_closed_trades=min_closed_trades,
            checkpoint_dir=train_dir, resume=bool(resume and train_dir is not None
                and (train_dir / "grid-state.json").exists()),
            checkpoint_every=checkpoint_every,
        )
        if search["best_params"] is None:
            raise BacktestError("样本内没有可用参数组合，无法进行样本外验证")
        train_result = search
        _persist_json_state(state_path, {
            "schema_version": 1, "identity": identity,
            "train_result": train_result, "result": None,
        })

    from .engine import run_backtest
    test_start = train_end + timedelta(days=1)
    test_config = replace(
        base_config, start_date=test_start,
        strategy_params={**(base_config.strategy_params or {}), **train_result["best_params"]},
    )
    test_result = run_backtest(
        test_config,
        **({
            "checkpoint_path": test_checkpoint,
            "resume_from": test_checkpoint if test_checkpoint.exists() else None,
            "checkpoint_every": checkpoint_every,
            "run_id": test_run_id,
        } if root is not None else {}),
    )
    test_metrics = _metric_snapshot(test_result)
    result = {
        "method": "holdout",
        "objective": objective,
        "train_period": [base_config.start_date.isoformat(), train_end.isoformat()],
        "test_period": [test_start.isoformat(), base_config.end_date.isoformat()],
        "optimization": train_result,
        "selected_params": train_result["best_params"],
        "train_metrics": train_result["best_metrics"],
        "test_metrics": test_metrics,
        "generalization_gap": {
            key: (train_result["best_metrics"].get(key) - test_metrics.get(key)
                  if train_result["best_metrics"].get(key) is not None and test_metrics.get(key) is not None
                  else None)
            for key in ("total_return", "annualized_return", "sharpe_ratio", "max_drawdown")
        },
        "warning": "样本外区间只使用样本内选出的参数运行一次；单次划分仍可能受市场阶段影响。",
    }
    _persist_json_state(state_path, {
        "schema_version": 1, "identity": identity,
        "train_result": train_result, "result": result,
    })
    return result


def _positive_days(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} 必须是正整数（自然日）")


def walk_forward_validation(base_config: BacktestConfig,
                             parameter_space: Mapping[str, Sequence[Any]], *,
                             train_window_days: int = 504,
                             test_window_days: int = 63,
                             step_days: int | None = None,
                             objective: str = "sharpe_ratio",
                             max_combinations: int = 100,
                             min_closed_trades: int = 0) -> dict[str, Any]:
    """Rolling walk-forward; window sizes are calendar days, not sessions."""
    _validate_config(base_config)
    _positive_days("train_window_days", train_window_days)
    _positive_days("test_window_days", test_window_days)
    if step_days is None:
        step_days = test_window_days
    _positive_days("step_days", step_days)
    if step_days < test_window_days:
        raise ValueError("step_days 不得小于 test_window_days，避免样本外区间重叠")
    _validate_search_options(objective, max_combinations, min_closed_trades)
    _normalize_space(parameter_space)

    folds = []
    train_start = base_config.start_date
    fold_no = 1
    while True:
        train_end = train_start + timedelta(days=train_window_days - 1)
        test_start = train_end + timedelta(days=1)
        test_end = test_start + timedelta(days=test_window_days - 1)
        if test_end > base_config.end_date:
            break
        train_config = replace(base_config, start_date=train_start, end_date=train_end)
        fold: dict[str, Any] = {
            "fold": fold_no,
            "train_period": [train_start.isoformat(), train_end.isoformat()],
            "test_period": [test_start.isoformat(), test_end.isoformat()],
        }
        try:
            search = _run_grid(
                train_config, parameter_space, objective=objective,
                max_combinations=max_combinations,
                min_closed_trades=min_closed_trades,
            )
            fold["optimization"] = search
            if search["best_params"] is None:
                fold["status"] = "failed"
                fold["error"] = "样本内没有可用参数组合"
            else:
                from .engine import run_backtest
                test_config = replace(
                    base_config,
                    start_date=test_start,
                    end_date=test_end,
                    strategy_params={**(base_config.strategy_params or {}), **search["best_params"]},
                )
                test_result = run_backtest(test_config)
                fold["status"] = "ok"
                fold["selected_params"] = search["best_params"]
                fold["train_metrics"] = search["best_metrics"]
                fold["test_metrics"] = _metric_snapshot(test_result)
        except Exception as exc:
            fold["status"] = "failed"
            fold["error"] = f"{type(exc).__name__}: {exc}"
        folds.append(fold)
        fold_no += 1
        train_start += timedelta(days=step_days)

    valid = [fold for fold in folds if fold.get("status") == "ok"]
    if not folds:
        raise ValueError("日期范围不足以形成一个完整的训练窗口和样本外窗口")
    if not valid:
        raise BacktestError("Walk-forward 所有窗口均失败，无法汇总样本外表现")

    metric_names = ("total_return", "annualized_return", "max_drawdown", "sharpe_ratio", "win_rate")
    summary = {}
    for name in metric_names:
        values = [float(f["test_metrics"][name]) for f in valid
                  if f["test_metrics"].get(name) is not None
                  and math.isfinite(float(f["test_metrics"][name]))]
        summary[name] = {
            "mean": statistics.mean(values) if values else None,
            "median": statistics.median(values) if values else None,
            "observations": len(values),
        }
    compounded = 1.0
    compoundable = len(valid) == len(folds)
    if compoundable:
        for previous, current in zip(valid, valid[1:]):
            try:
                previous_end = date.fromisoformat(previous["test_period"][1])
                current_start = date.fromisoformat(current["test_period"][0])
            except (KeyError, TypeError, ValueError):
                compoundable = False
                break
            if current_start != previous_end + timedelta(days=1):
                compoundable = False
                break
    for fold in valid:
        value = fold["test_metrics"].get("total_return")
        if value is None or isinstance(value, bool):
            compoundable = False
            continue
        try:
            numeric_return = float(value)
        except (TypeError, ValueError, OverflowError):
            compoundable = False
            continue
        if not math.isfinite(numeric_return) or numeric_return <= -1.0:
            compoundable = False
            continue
        compounded *= 1.0 + numeric_return
    return {
        "method": "walk_forward",
        "objective": objective,
        "train_window_days": train_window_days,
        "test_window_days": test_window_days,
        "step_days": step_days,
        "fold_count": len(folds),
        "successful_folds": len(valid),
        "failed_folds": len(folds) - len(valid),
        "oos_compounded_return": compounded - 1.0 if compoundable else None,
        "oos_compounded_return_complete": compoundable,
        "oos_fold_metric_summary": summary,
        "folds": folds,
        "warning": (
            "窗口长度按自然日计算，回测引擎按数据库交易日历执行；"
            "各窗口独立重置初始资金，复合收益仅用于顺序拼接各折样本外收益，"
            "未模拟跨折持仓连续性；若任一折失败或总收益无效，则不报告复合收益。"
        ),
    }
