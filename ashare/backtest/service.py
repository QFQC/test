"""Application services for managed single- and multi-strategy backtests."""
from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from .config_loader import load_backtest_config
from .engine import run_backtest, run_multi_strategy_backtest
from .models import BacktestConfig, BacktestError
from .report import export_result_bundle
from .run_registry import BacktestRunRegistry, summarize_result


def _resolve_config(config, config_path, overrides):
    if (config is None) == (config_path is None):
        raise ValueError("config 与 config_path 必须且只能提供一个")
    if config_path is not None:
        config = load_backtest_config(config_path, overrides=overrides)
    elif overrides:
        raise ValueError("直接传入 BacktestConfig 时不接受 overrides")
    if not isinstance(config, BacktestConfig):
        raise TypeError("config 必须是 BacktestConfig")
    return config


def _checkpoint_run_id(path):
    def reject_duplicate_keys(pairs):
        payload = {}
        for key, value in pairs:
            if key in payload:
                raise BacktestError("续跑检查点包含重复 JSON 字段")
            payload[key] = value
        return payload

    def reject_non_finite(_value):
        raise BacktestError("续跑检查点包含非有限 JSON 数值")

    try:
        payload = json.loads(
            Path(path).expanduser().read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_non_finite,
        )
    except BacktestError:
        raise
    except (OSError, json.JSONDecodeError, RecursionError, TypeError, UnicodeError, ValueError) as exc:
        raise BacktestError(f"无法读取续跑检查点任务标识：{path}") from exc
    value = payload.get("run_id") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", value):
        raise BacktestError("续跑检查点缺少有效 run_id")
    return value


def _run_managed(config, runner, *, config_path=None, output_dir=None,
                 checkpoint_path=None, resume_from=None, checkpoint_every=1,
                 run_id=None, task_store_dir=None, experiment_id=None,
                 tags=None, notes="", runner_kwargs=None, task_config=None, resume_expected_status=None,
                 persist_external_inputs=False, owner_id: str | None = None):
    if os.getenv("STOCK1_DATABASE_AUTO_INIT", "true").strip().lower() in {
        "0", "false", "no", "off"
    }:
        from ashare.database import assert_schema_migrated

        assert_schema_migrated()
    if task_store_dir is None:
        task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR") or None
    registry = BacktestRunRegistry(task_store_dir) if task_store_dir is not None else None
    resolved_run_id = run_id
    if resume_from is not None:
        checkpoint_id = _checkpoint_run_id(resume_from)
        if resolved_run_id is not None and resolved_run_id != checkpoint_id:
            raise BacktestError("指定 run_id 与检查点 run_id 不一致")
        resolved_run_id = checkpoint_id
    elif registry is not None and resolved_run_id is None:
        resolved_run_id = uuid.uuid4().hex

    if registry is not None:
        if resume_from is not None:
            record = registry.get_run(resolved_run_id)
            metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
            if metadata.get("owner_id") != (str(owner_id) if owner_id is not None else None):
                raise BacktestError("回测任务归属与当前执行账户不一致，拒绝续跑")
            if experiment_id and record.get("experiment_id") != experiment_id:
                raise BacktestError("续跑任务所属实验与指定 experiment_id 不一致")
            saved_fp = record.get("config_fingerprint")
            from .run_registry import config_snapshot
            if saved_fp != config_snapshot(task_config if task_config is not None else config)["sha256"]:
                raise BacktestError("续跑配置与任务注册记录不一致")
            record = registry.start_resume(
                resolved_run_id, checkpoint_path=resume_from,
                expected_status=resume_expected_status,
            )
        else:
            record = registry.create_run(
                run_id=resolved_run_id, config=(task_config if task_config is not None else config), config_path=config_path,
                experiment_id=experiment_id, tags=tags, notes=notes,
                checkpoint_path=checkpoint_path, output_dir=output_dir,
                metadata={"owner_id": str(owner_id) if owner_id is not None else None},
            )

    try:
        effective_runner_kwargs = dict(runner_kwargs or {})
        if persist_external_inputs and registry is not None:
            effective_runner_kwargs["external_input_artifact_dir"] = (
                registry.root / "artifacts"
            )
        result = runner(
            config, checkpoint_path=checkpoint_path, resume_from=resume_from,
            checkpoint_every=checkpoint_every, run_id=resolved_run_id,
            **effective_runner_kwargs,
        )
        if output_dir is not None:
            export_result_bundle(result, output_dir)
            result.metadata["report_directory"] = str(Path(output_dir).expanduser().resolve())
        if registry is not None:
            result.metadata["task_store_directory"] = str(registry.root)
            result.metadata["experiment_id"] = experiment_id or record.get("experiment_id")
            result.metadata["run_id"] = resolved_run_id
            registry.update_run(
                resolved_run_id, status="completed", result=summarize_result(result),
                output_dir=output_dir,
            )
        return result
    except Exception as exc:
        if registry is not None:
            try:
                registry.update_run(resolved_run_id, status="failed",
                                    error=f"{type(exc).__name__}: {exc}")
            except Exception:
                # Preserve the original backtest exception; registry failure is
                # recoverable from the last atomic task record.
                pass
        raise


def run_backtest_service(config: BacktestConfig | None = None, *, config_path: str | Path | None = None,
                         overrides: dict[str, Any] | None = None, output_dir: str | Path | None = None,
                         checkpoint_path: str | Path | None = None,
                         resume_from: str | Path | None = None,
                         checkpoint_every: int = 1, run_id: str | None = None,
                         task_store_dir: str | Path | None = None,
                         experiment_id: str | None = None, tags=None, notes: str = "",
                         resume_expected_status=None, owner_id: str | None = None):
    """Validate, run, and optionally register/export a single-strategy backtest."""
    config = _resolve_config(config, config_path, overrides)
    import ashare.strategies  # noqa: F401
    from ashare.strategies.strategy_registry import strategy_registry
    if not strategy_registry.contains(config.strategy_name):
        raise BacktestError(f"未知策略：{config.strategy_name!r}")
    return _run_managed(
        config, run_backtest, config_path=config_path, output_dir=output_dir,
        checkpoint_path=checkpoint_path, resume_from=resume_from,
        checkpoint_every=checkpoint_every, run_id=run_id,
        task_store_dir=task_store_dir, experiment_id=experiment_id,
        tags=tags, notes=notes, resume_expected_status=resume_expected_status,
        persist_external_inputs=True, owner_id=owner_id,
    )


def run_multi_strategy_backtest_service(config: BacktestConfig, multi_strategy_config, *,
                                         output_dir=None, checkpoint_path=None,
                                         resume_from=None, checkpoint_every=1,
                                         run_id=None, task_store_dir=None,
                                         experiment_id=None, tags=None, notes="", resume_expected_status=None,
                                         owner_id: str | None = None):
    """Managed service entry point for a shared-account multi-strategy run."""
    if not isinstance(config, BacktestConfig):
        raise TypeError("config 必须是 BacktestConfig")
    from .multi_strategy import MultiStrategyConfig
    if not isinstance(multi_strategy_config, MultiStrategyConfig):
        raise TypeError("multi_strategy_config 必须是 MultiStrategyConfig")
    import ashare.strategies  # noqa: F401
    from ashare.strategies.strategy_registry import strategy_registry
    unknown = [spec.name for spec in multi_strategy_config.strategies
               if not strategy_registry.contains(spec.name)]
    if unknown:
        raise BacktestError(f"未知策略：{unknown}")
    return _run_managed(
        config, run_multi_strategy_backtest, output_dir=output_dir,
        checkpoint_path=checkpoint_path, resume_from=resume_from,
        checkpoint_every=checkpoint_every, run_id=run_id,
        task_store_dir=task_store_dir, experiment_id=experiment_id,
        tags=tags, notes=notes, resume_expected_status=resume_expected_status,
        runner_kwargs={"multi_strategy_config": multi_strategy_config},
        persist_external_inputs=True,
        owner_id=owner_id,
        task_config={"backtest": config, "multi_strategy": {
            "allocation_mode": multi_strategy_config.allocation_mode,
            "conflict_policy": multi_strategy_config.conflict_policy,
            "strategies": [{"name": spec.name, "weight": spec.weight,
                            "params": spec.params, "stock_pool": spec.stock_pool}
                           for spec in multi_strategy_config.strategies],
        }},
    )

def export_backtest_external_inputs(run_id: str, destination: str | Path, *,
                                    task_store_dir: str | Path | None = None) -> dict:
    """Export a completed managed run's verified external inputs as a portable bundle."""
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id 必须是非空字符串")
    if task_store_dir is None:
        task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR") or None
    if task_store_dir is None:
        raise BacktestError("未配置回测任务注册目录，无法导出外部输入")
    from .portable_inputs import export_external_inputs

    registry = BacktestRunRegistry(task_store_dir)
    return export_external_inputs(registry, run_id.strip(), destination)


def import_backtest_external_inputs(bundle_path: str | Path, artifact_root: str | Path) -> dict:
    """Import and verify a portable input bundle into the destination artifact store."""
    from .portable_inputs import import_external_inputs

    return import_external_inputs(bundle_path, artifact_root)


def prepare_backtest_config_from_portable_inputs(
    config: BacktestConfig, bundle_path: str | Path, artifact_root: str | Path,
) -> BacktestConfig:
    """Import portable artifacts and return a config bound to their verified paths."""
    from .portable_inputs import (
        apply_external_inputs_to_config,
        import_external_inputs,
    )

    imported_paths = import_external_inputs(bundle_path, artifact_root)
    return apply_external_inputs_to_config(config, imported_paths)



def export_backtest_replay_bundle(run_id: str, destination: str | Path, *,
                                  task_store_dir: str | Path | None = None) -> dict:
    """Export a completed owner's full replay envelope."""
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id 必须是非空字符串")
    if task_store_dir is None:
        task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR") or None
    if task_store_dir is None:
        raise BacktestError("未配置回测任务注册目录，无法导出复现封套")
    from .portable_inputs import export_replay_bundle
    return export_replay_bundle(BacktestRunRegistry(task_store_dir), run_id.strip(), destination)
