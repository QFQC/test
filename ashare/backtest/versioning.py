"""Reproducibility manifests for strategy code, parameters and input data.

The manifest supports both BacktestConfig instances and the nested task snapshot
used by the managed multi-strategy service. It hashes source files without
importing business modules or opening the market database.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
from pathlib import Path, PureWindowsPath
from typing import Any, Mapping


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=lambda obj: obj.isoformat() if hasattr(obj, "isoformat") else str(obj),
    ).encode("utf-8")


def sha256_payload(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _mapping(value: Any) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _config_parts(config: Any) -> tuple[Any, Mapping, Mapping]:
    """Return (single config object, multi config mapping, outer mapping)."""
    if isinstance(config, Mapping):
        outer = config
        backtest = outer.get("backtest", outer)
        multi = outer.get("multi_strategy", {})
        return backtest, _mapping(multi), outer
    return config, {}, {}


def _strategy_names(config: Any) -> list[str]:
    backtest, multi, outer = _config_parts(config)
    names: list[str] = []

    # Multi-strategy names are authoritative when the run has a multi-strategy
    # section; the placeholder strategy_name on BacktestConfig is not a member.
    specs = multi.get("strategies") or multi.get("strategy_specs")
    if specs is None:
        specs = outer.get("strategies") or outer.get("strategy_specs")
    if isinstance(specs, Mapping):
        specs = list(specs.values())
    if isinstance(specs, (list, tuple)):
        for spec in specs:
            if isinstance(spec, Mapping) and spec.get("name"):
                names.append(str(spec["name"]))
            elif getattr(spec, "name", None):
                names.append(str(spec.name))

    if not names:
        if isinstance(backtest, Mapping):
            value = backtest.get("strategy_name")
        else:
            value = getattr(backtest, "strategy_name", None)
        if value:
            names.append(str(value))
    return sorted(set(names))


def _safe_strategy_stem(name: str) -> bool:
    # Reject POSIX and Windows traversal/separator forms on every platform.
    return bool(name and name not in {".", ".."}
                and Path(name).name == name
                and PureWindowsPath(name).name == name
                and "/" not in name and "\\" not in name)


def build_strategy_code_manifest(config: Any, *, project_root: str | Path | None = None) -> dict:
    """Hash selected strategy modules plus the strategy execution dependencies."""
    root = Path(project_root).expanduser().resolve() if project_root else Path(__file__).resolve().parents[2]
    names = _strategy_names(config)
    strategies_dir = root / "ashare" / "strategies"
    candidates: set[Path] = set()
    rejected_names = []
    for name in names:
        if not _safe_strategy_stem(name):
            rejected_names.append(name)
            continue
        candidate = strategies_dir / f"{name}.py"
        if candidate.is_file():
            candidates.add(candidate)

    # Shared code actually imported by strategy implementations / execution.
    # Include the correctly located risk filter (ashare/strategies, not analysis).
    shared = [
        strategies_dir / "__init__.py",
        strategies_dir / "strategy_base.py",
        strategies_dir / "strategy_context.py",
        strategies_dir / "strategy_models.py",
        strategies_dir / "strategy_registry.py",
        strategies_dir / "strategy_utils.py",
        strategies_dir / "strategy_service.py",
        strategies_dir / "position_sizing.py",
        strategies_dir / "risk_filter.py",
        root / "ashare" / "analysis" / "factor_service.py",
        root / "ashare" / "analysis" / "technical_factors.py",
        root / "ashare" / "analysis" / "fundamental_factors.py",
    ]
    candidates.update(path for path in shared if path.is_file())

    files = []
    missing = []
    for name in names:
        if _safe_strategy_stem(name) and not (strategies_dir / f"{name}.py").is_file():
            missing.append(f"ashare/strategies/{name}.py")
    for path in sorted(candidates, key=lambda item: item.as_posix()):
        files.append({"path": path.relative_to(root).as_posix(),
                      "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})

    selected = {item["path"] for item in files}
    missing_shared = [path.relative_to(root).as_posix() for path in shared if path.exists() is False]
    has_strategy_source = any(
        item.startswith("ashare/strategies/")
        and not item.rsplit("/", 1)[-1] in {
            "__init__.py", "strategy_base.py", "strategy_context.py",
            "strategy_models.py", "strategy_registry.py", "strategy_utils.py",
            "strategy_service.py", "position_sizing.py", "risk_filter.py",
        }
        for item in selected
    )
    status = "available" if names and has_strategy_source and not missing and not missing_shared else "unavailable"
    payload = {"strategy_names": names, "files": files,
               "missing_strategy_files": missing, "rejected_strategy_names": rejected_names,
               "missing_shared_files": missing_shared}
    warnings = []
    if missing:
        warnings.append("部分策略源码文件缺失")
    if rejected_names:
        warnings.append("存在不安全或无效的策略名称，已跳过")
    if missing_shared:
        warnings.append("部分共享依赖源码文件缺失")
    if not has_strategy_source:
        warnings.append("未找到对应策略源码；不能确认策略代码版本")
    return {
        "status": status,
        "version": sha256_payload(payload) if status == "available" else None,
        "algorithm": "sha256", "strategy_names": names, "files": files,
        "missing_strategy_files": missing,
        "rejected_strategy_names": rejected_names,
        "missing_shared_files": missing_shared,
        "warning": "; ".join(warnings) if warnings else None,
    }



# Core simulation modules whose changes can alter fills, positions, risk,
# corporate-action handling, performance, or checkpoint resume behavior.
_ENGINE_CODE_FILES = (
    "engine.py",
    "broker.py",
    "portfolio.py",
    "risk.py",
    "risk_manager.py",
    "commission.py",
    "limit_rules.py",
    "historical_rules.py",
    "market_events.py",
    "security_reorganizations.py",
    "data_loader.py",
    "multi_strategy.py",
    "portfolio_analytics.py",
    "benchmark.py",
    "performance.py",
    "checkpoint.py",
    "models.py",
)


def build_engine_code_manifest(*, project_root: str | Path | None = None) -> dict:
    """Fingerprint the backtest execution engine independently of strategy files.

    This makes comparisons sensitive to changes in execution, risk, corporate
    actions, portfolio accounting, performance calculations and resume state.
    """
    root = Path(project_root).expanduser().resolve() if project_root else Path(__file__).resolve().parents[2]
    backtest_dir = root / "ashare" / "backtest"
    files = []
    missing = []
    for name in _ENGINE_CODE_FILES:
        path = backtest_dir / name
        if not path.is_file():
            missing.append(f"ashare/backtest/{name}")
            continue
        files.append({
            "path": path.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    status = "available" if not missing and files else "unavailable"
    payload = {"files": files, "missing_files": missing}
    return {
        "status": status,
        "version": sha256_payload(payload) if status == "available" else None,
        "algorithm": "sha256",
        "files": files,
        "missing_files": missing,
        "warning": "部分回测执行依赖源码缺失，不能确认执行引擎版本" if missing else None,
    }

def build_parameter_manifest(config: Any) -> dict:
    """Fingerprint both the base config and every multi-strategy spec parameter."""
    backtest, multi, outer = _config_parts(config)
    if isinstance(backtest, Mapping):
        base_params = backtest.get("strategy_params") or {}
    else:
        base_params = getattr(backtest, "strategy_params", {}) or {}
    if not isinstance(base_params, Mapping):
        base_params = {"_raw": base_params}

    specs = multi.get("strategies") or multi.get("strategy_specs") or []
    if isinstance(specs, Mapping):
        specs = list(specs.values())
    strategy_params = {}
    if isinstance(specs, (list, tuple)):
        for spec in specs:
            if isinstance(spec, Mapping):
                name, params = spec.get("name"), spec.get("params") or {}
            else:
                name, params = getattr(spec, "name", None), getattr(spec, "params", {}) or {}
            if name:
                strategy_params[str(name)] = dict(params) if isinstance(params, Mapping) else {"_raw": params}

    strategy_version_ref = (
        backtest.get("strategy_version_ref") if isinstance(backtest, Mapping)
        else getattr(backtest, "strategy_version_ref", None)
    )
    snapshot = {
        "backtest_strategy_params": dict(base_params),
        "strategy_version_ref": dict(strategy_version_ref) if isinstance(strategy_version_ref, Mapping) else None,
        "multi_strategy": {
            "allocation_mode": multi.get("allocation_mode"),
            "conflict_policy": multi.get("conflict_policy"),
            "strategies": strategy_params,
        },
    }
    # Preserve any legacy top-level strategy_params snapshot if a caller uses
    # the older flat dictionary shape.
    if not multi and isinstance(outer, Mapping) and outer.get("strategy_params"):
        snapshot["backtest_strategy_params"] = dict(outer["strategy_params"])
    normalized = json.loads(_canonical(snapshot).decode("utf-8"))
    return {"version": sha256_payload(normalized), "algorithm": "sha256",
            "parameters": normalized}


def build_data_manifest(input_fingerprint: str | None) -> dict:
    if not isinstance(input_fingerprint, str) or len(input_fingerprint) != 64:
        return {"status": "unavailable", "version": None, "algorithm": "sha256",
                "warning": "尚无完整回测输入数据指纹；不能确认数据版本"}
    try:
        int(input_fingerprint, 16)
    except ValueError:
        return {"status": "unavailable", "version": None, "algorithm": "sha256",
                "warning": "输入数据指纹格式无效"}
    return {"status": "available", "version": input_fingerprint.lower(), "algorithm": "sha256"}



_RUNTIME_DISTRIBUTIONS = (
    "numpy", "pandas", "SQLAlchemy", "baostock", "PyYAML", "fastapi",
    "starlette", "uvicorn", "APScheduler", "prometheus-client", "PyMySQL", "pypdf",
)


def build_runtime_manifest(*, project_root: str | Path | None = None) -> dict:
    """Fingerprint the interpreter, installed packages and dependency specification."""
    root = Path(project_root).expanduser().resolve() if project_root else Path(__file__).resolve().parents[2]
    packages = {}
    missing_packages = []
    for distribution in _RUNTIME_DISTRIBUTIONS:
        try:
            packages[distribution] = importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError:
            missing_packages.append(distribution)
    dependency_files = []
    missing_dependency_files = []
    for name in ("requirements.txt",):
        path = root / name
        if not path.is_file():
            missing_dependency_files.append(name)
        else:
            dependency_files.append({"path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    payload = {
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "packages": packages,
        "missing_packages": missing_packages,
        "dependency_files": dependency_files,
        "missing_dependency_files": missing_dependency_files,
    }
    available = not missing_packages and not missing_dependency_files
    warnings = []
    if missing_packages:
        warnings.append("运行环境缺少必要依赖版本信息")
    if missing_dependency_files:
        warnings.append("运行环境依赖清单文件缺失")
    return {
        "status": "available" if available else "unavailable",
        "version": sha256_payload(payload) if available else None,
        "algorithm": "sha256",
        **payload,
        "warning": "; ".join(warnings) if warnings else None,
    }


def refresh_pipeline_fingerprint(manifest: dict) -> dict:
    """Refresh the aggregate fingerprint after a component manifest changes."""
    if not isinstance(manifest, dict):
        raise TypeError("pipeline manifest must be a dictionary")
    payload = {key: value for key, value in manifest.items() if key != "pipeline_fingerprint"}
    manifest["pipeline_fingerprint"] = {
        "algorithm": "sha256",
        "version": sha256_payload(payload),
    }
    return manifest


def build_version_manifest(config: Any, *, input_fingerprint: str | None = None,
                           project_root: str | Path | None = None,
                           quality_evidence: Mapping | None = None) -> dict:
    manifest = {
        "schema_version": 4,
        "strategy_code": build_strategy_code_manifest(config, project_root=project_root),
        "execution_code": build_engine_code_manifest(project_root=project_root),
        "parameters": build_parameter_manifest(config),
        "data": build_data_manifest(input_fingerprint),
        "runtime": build_runtime_manifest(project_root=project_root),
        "quality_evidence": dict(quality_evidence or {
            "status": "unavailable", "warning": "尚无本次执行的数据质量与 PIT 证据",
        }),
    }
    return refresh_pipeline_fingerprint(manifest)
