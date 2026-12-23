"""Managed parameter-optimization and validation services.

These functions explicitly run optimization only when called by the application.
They register completed trial metadata/results in the JSON experiment registry.
"""
from __future__ import annotations

from pathlib import Path
import uuid
from .models import BacktestConfig
from .run_registry import BacktestRunRegistry, _registry_file_lock
from .optimization import optimize_parameters, optimize_with_holdout, walk_forward_validation


def run_registered_optimization(base_config: BacktestConfig, parameter_space, *,
                                task_store_dir: str | Path,
                                experiment_id: str,
                                method: str = "grid_search",
                                tags=None, notes: str = "",
                                batch_id: str | None = None,
                                resume_execution: bool = False,
                                owner_id: str | None = None,
                                **options):
    """Execute one optimization method and register all trials as one batch.

    Supported methods: grid_search, holdout, walk_forward. The caller controls
    when this function is invoked; importing it does not run any backtests.
    """
    if not isinstance(base_config, BacktestConfig):
        raise TypeError("base_config 必须是 BacktestConfig")
    if base_config.strategy_name == "ml_stock_pool":
        from ashare.strategies.ml_stock_pool import clear_walk_forward_model_cache
        clear_walk_forward_model_cache()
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
    if resume_execution and (method not in {"grid_search", "holdout", "walk_forward"} or not batch_id):
        raise ValueError("当前仅支持使用原 batch_id 恢复 grid_search、holdout 或 walk_forward 执行")
    batch_id = batch_id or uuid.uuid4().hex
    registry = BacktestRunRegistry(task_store_dir)
    if method in {"grid_search", "holdout", "walk_forward"}:
        checkpoint_parent = registry.root / "optimization_checkpoints"
        if checkpoint_parent.is_symlink():
            raise ValueError("优化检查点目录不得是符号链接")
        checkpoint_parent.mkdir(mode=0o700, exist_ok=True)
        checkpoint_parent.chmod(0o700)
        checkpoint_dir = checkpoint_parent / batch_id
        if checkpoint_dir.is_symlink():
            raise ValueError("优化批次检查点不得是符号链接")
        checkpoint_dir.mkdir(mode=0o700, exist_ok=True)
        checkpoint_dir.chmod(0o700)
        with _registry_file_lock(registry.root, f"optimization-execution-{batch_id}"):
            result = runners[method](
                base_config, parameter_space, checkpoint_dir=checkpoint_dir,
                resume=resume_execution, **options,
            )
            batch = registry.register_optimization_result(
                result=result, base_config=base_config, experiment_id=experiment_id,
                batch_id=batch_id, tags=tags, notes=notes, owner_id=owner_id,
            )
    else:
        non_grid_options = {key: value for key, value in options.items() if key != "checkpoint_every"}
        result = runners[method](base_config, parameter_space, **non_grid_options)
        batch = registry.register_optimization_result(
            result=result, base_config=base_config, experiment_id=experiment_id,
            batch_id=batch_id, tags=tags, notes=notes, owner_id=owner_id,
        )
    return {"result": result, "batch": batch}
