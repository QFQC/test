"""Managed parameter-optimization and validation services.

These functions explicitly run optimization only when called by the application.
They register completed trial metadata/results in the JSON experiment registry.
"""
from __future__ import annotations

from pathlib import Path
import uuid
from .models import BacktestConfig
from .run_registry import BacktestRunRegistry
from .optimization import optimize_parameters, optimize_with_holdout, walk_forward_validation


def run_registered_optimization(base_config: BacktestConfig, parameter_space, *,
                                task_store_dir: str | Path,
                                experiment_id: str,
                                method: str = "grid_search",
                                tags=None, notes: str = "",
                                batch_id: str | None = None,
                                resume_execution: bool = False,
                                **options):
    """Execute one optimization method and register all trials as one batch.

    Supported methods: grid_search, holdout, walk_forward. The caller controls
    when this function is invoked; importing it does not run any backtests.
    """
    if not isinstance(base_config, BacktestConfig):
        raise TypeError("base_config 必须是 BacktestConfig")
    if not isinstance(task_store_dir, (str, Path)) or not str(task_store_dir).strip():
        raise ValueError("task_store_dir 必须是非空路径")
    if not isinstance(experiment_id, str) or not experiment_id.strip():
        raise ValueError("experiment_id 必须是非空字符串")
    runners = {
        "grid_search": optimize_parameters,
        "holdout": optimize_with_holdout,
        "walk_forward": walk_forward_validation,
    }
    if method not in runners:
        raise ValueError(f"不支持的优化方法：{method}")
    if not isinstance(resume_execution, bool):
        raise TypeError("resume_execution 必须是 bool")
    if resume_execution and (method != "grid_search" or not batch_id):
        raise ValueError("当前仅支持使用原 batch_id 恢复 grid_search 执行")
    batch_id = batch_id or uuid.uuid4().hex
    if method == "grid_search":
        checkpoint_dir = Path(task_store_dir).expanduser().resolve() / "optimization_checkpoints" / batch_id
        result = optimize_parameters(
            base_config, parameter_space, checkpoint_dir=checkpoint_dir,
            resume=resume_execution, **options,
        )
    else:
        result = runners[method](base_config, parameter_space, **options)
    registry = BacktestRunRegistry(task_store_dir)
    batch = registry.register_optimization_result(
        result=result, base_config=base_config, experiment_id=experiment_id,
        batch_id=batch_id, tags=tags, notes=notes,
    )
    return {"result": result, "batch": batch}
