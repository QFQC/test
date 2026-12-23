"""File-based backtest run and experiment registry (no database dependency).

The registry stores task metadata and result summaries as JSON. It never opens,
creates, migrates, or writes the market-data database.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
import time
from contextlib import contextmanager
from functools import wraps
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from .checkpoint import fingerprint_payload
from .versioning import build_version_manifest
from .models import BacktestError

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_NON_RESUMABLE = {"completed", "cancelled"}
_FINALIZED = {"completed", "failed", "cancelled"}



@contextmanager
def _registry_file_lock(root: Path, lock_name: str):
    """Cross-process advisory lock for one registry record (Windows/POSIX)."""
    lock_dir = root / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{lock_name}.lock"
    stream = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            deadline = time.monotonic() + 30.0
            while True:
                try:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"等待注册表文件锁超时：{lock_name}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        stream.close()


def _registry_locked(kind: str, argument: str):
    """Serialize read-modify-write operations for the addressed registry item."""
    def decorate(function):
        @wraps(function)
        def wrapped(self, *args, **kwargs):
            from inspect import signature
            bound = signature(function).bind_partial(self, *args, **kwargs)
            value = bound.arguments.get(argument)
            if value is None:
                return function(self, *args, **kwargs)
            safe = _safe_id(value, f"{kind}_id")
            with _registry_file_lock(self.root, f"{kind}-{safe}"):
                return function(self, *args, **kwargs)
        return wrapped
    return decorate


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, set):
        return sorted(value)
    if hasattr(value, "item"):
        return value.item()
    raise TypeError(f"无法序列化注册信息：{type(value).__name__}")


def _safe_id(value: str, field: str = "id") -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{field} 仅允许 1-80 位字母、数字、点、下划线和连字符")
    return value


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True, default=_json_default)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
        # The file fsync protects JSON contents; syncing the parent directory
        # makes the atomic rename durable across a sudden power loss.
        directory_fd = os.open(
            str(path.parent),
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
        )
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise BacktestError(f"任务注册文件损坏或不可读取：{path}") from exc
    if not isinstance(value, dict):
        raise BacktestError(f"任务注册文件格式无效：{path}")
    return value


def config_snapshot(config) -> dict:
    """Return a stable, JSON-safe configuration snapshot and SHA-256 digest."""
    raw = asdict(config) if is_dataclass(config) else dict(config)
    safe = json.loads(json.dumps(raw, ensure_ascii=False, default=_json_default))
    return {"config": safe, "sha256": fingerprint_payload(safe)}


def summarize_result(result) -> dict:
    """Persist only comparable headline metrics, not the potentially large curves."""
    return {
        "strategy_name": result.strategy_name,
        "start_date": result.start_date.isoformat(),
        "end_date": result.end_date.isoformat(),
        "initial_cash": float(result.initial_cash),
        "final_equity": float(result.final_equity),
        "total_return": float(result.total_return),
        "annualized_return": float(result.annualized_return),
        "max_drawdown": float(result.max_drawdown),
        "annualized_volatility": None if result.annualized_volatility is None else float(result.annualized_volatility),
        "sharpe_ratio": None if result.sharpe_ratio is None else float(result.sharpe_ratio),
        "calmar_ratio": None if result.calmar_ratio is None else float(result.calmar_ratio),
        "turnover": None if result.turnover is None else float(result.turnover),
        "total_trading_costs": float(result.total_trading_costs),
        "benchmark_return": result.benchmark_return,
        "strategy_aligned_return": result.strategy_aligned_return,
        "excess_return": result.excess_return,
        "benchmark_correlation": result.benchmark_correlation,
        "benchmark_aligned_sessions": result.benchmark_aligned_sessions,
        "win_rate": None if result.win_rate is None else float(result.win_rate),
        "profit_loss_ratio": None if result.profit_loss_ratio is None else float(result.profit_loss_ratio),
        "trade_count": len(result.trades),
        "order_count": len(result.orders),
        "warnings_count": len(result.warnings),
        "input_fingerprint": (result.metadata or {}).get("input_fingerprint"),
        "data_fingerprint": (result.metadata or {}).get("data_fingerprint"),
        "data_manifest": (result.metadata or {}).get("data_manifest"),
        "data_quality_passed": (result.metadata or {}).get("data_quality_passed"),
        "data_quality_mode": (result.metadata or {}).get("data_quality_mode"),
        "data_quality_evidence": (result.metadata or {}).get("data_quality_evidence"),
        "point_in_time_fundamentals": (result.metadata or {}).get("point_in_time_fundamentals"),
        "point_in_time_fundamentals_status": (result.metadata or {}).get("point_in_time_fundamentals_status"),
        "point_in_time_fundamentals_evidence": (result.metadata or {}).get("point_in_time_fundamentals_evidence"),
        "corporate_action_coverage": (result.metadata or {}).get("corporate_action_coverage"),
        "run_id": (result.metadata or {}).get("run_id"),
    }


class BacktestRunRegistry:
    """A small file registry for reproducible runs and experiment grouping.

    One process should own a given run ID at a time. Individual JSON updates are
    atomic; task records are independent so unrelated runs can execute in parallel.
    """

    SCHEMA_VERSION = 1

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root).expanduser().resolve()
        self.runs_dir = self.root / "runs"
        self.experiments_dir = self.root / "experiments"
        self.optimization_batches_dir = self.root / "optimization_batches"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.experiments_dir.mkdir(parents=True, exist_ok=True)
        self.optimization_batches_dir.mkdir(parents=True, exist_ok=True)

    def _run_path(self, run_id: str) -> Path:
        return self.runs_dir / f"{_safe_id(run_id, 'run_id')}.json"

    def _experiment_path(self, experiment_id: str) -> Path:
        return self.experiments_dir / f"{_safe_id(experiment_id, 'experiment_id')}.json"

    @_registry_locked("experiment", "experiment_id")
    def ensure_experiment(self, experiment_id: str, *, description: str = "", tags=None) -> dict:
        path = self._experiment_path(experiment_id)
        if path.exists():
            record = _read_json(path)
            if record.get("schema_version") != self.SCHEMA_VERSION:
                raise BacktestError("实验记录版本不受支持")
            if description and record.get("description") not in ("", description):
                raise BacktestError("同一 experiment_id 已存在不同 description")
            merged_tags = sorted(set(record.get("tags", [])) | set(tags or []))
            record["tags"] = merged_tags
            record["updated_at"] = _utc_now()
            _atomic_json(path, record)
            return record
        record = {
            "schema_version": self.SCHEMA_VERSION,
            "experiment_id": _safe_id(experiment_id, "experiment_id"),
            "description": str(description or ""),
            "tags": sorted(set(tags or [])),
            "run_ids": [],
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        }
        # The per-experiment lock makes the existence check and atomic replace
        # one cross-process read-modify-write operation.
        _atomic_json(path, record)
        return record

    @_registry_locked("run", "run_id")
    def create_run(self, *, run_id: str | None = None, config, config_path=None,
                   experiment_id: str | None = None, tags=None, notes: str = "",
                   checkpoint_path=None, output_dir=None, metadata=None) -> dict:
        run_id = _safe_id(run_id or uuid.uuid4().hex, "run_id")
        snapshot = config_snapshot(config)
        if experiment_id:
            self.ensure_experiment(experiment_id)
        record = {
            "schema_version": self.SCHEMA_VERSION,
            "run_id": run_id,
            "experiment_id": experiment_id,
            "status": "running",
            "attempt": 1,
            "revision": 1,
            "created_at": _utc_now(),
            "started_at": _utc_now(),
            "finished_at": None,
            "updated_at": _utc_now(),
            "config": snapshot["config"],
            "config_fingerprint": snapshot["sha256"],
            "config_path": str(Path(config_path).expanduser().resolve()) if config_path else None,
            "checkpoint_path": str(Path(checkpoint_path).expanduser().resolve()) if checkpoint_path else None,
            "output_dir": str(Path(output_dir).expanduser().resolve()) if output_dir else None,
            "tags": sorted(set(tags or [])),
            "notes": str(notes or ""),
            "result": None,
            "error": None,
            "metadata": dict(metadata or {}),
            "versions": build_version_manifest(config),
        }
        path = self._run_path(run_id)
        if path.exists():
            raise BacktestError(f"run_id 已存在，拒绝覆盖历史任务：{run_id}")
        _atomic_json(path, record)
        self._attach_to_experiment(experiment_id, run_id)
        return record

    @_registry_locked("run", "run_id")
    def start_resume(self, run_id: str, *, checkpoint_path=None, expected_status=None) -> dict:
        record = self.get_run(run_id)
        current_status = record.get("status")
        if expected_status is not None and current_status != expected_status:
            raise BacktestError(
                f"任务状态已从预期的 {expected_status} 变为 {current_status}，拒绝重复接管"
            )
        if current_status not in {"running", "failed"}:
            raise BacktestError(f"任务状态为 {current_status}，不能直接续跑")
        # Explicit --resume-from is treated as operator confirmation that the
        # previous process is no longer active.
        record["status"] = "running"
        record["attempt"] = int(record.get("attempt", 0)) + 1
        record["started_at"] = _utc_now()
        record["finished_at"] = None
        record["updated_at"] = _utc_now()
        record["revision"] = int(record.get("revision", 0)) + 1
        if checkpoint_path:
            record["checkpoint_path"] = str(Path(checkpoint_path).expanduser().resolve())
        record["error"] = None
        _atomic_json(self._run_path(run_id), record)
        return record

    @_registry_locked("experiment", "experiment_id")
    def _attach_to_experiment(self, experiment_id: str | None, run_id: str) -> None:
        if not experiment_id:
            return
        path = self._experiment_path(experiment_id)
        record = _read_json(path)
        if run_id not in record["run_ids"]:
            record["run_ids"].append(run_id)
            record["updated_at"] = _utc_now()
            _atomic_json(path, record)

    def get_run(self, run_id: str) -> dict:
        record = _read_json(self._run_path(run_id))
        versions = record.get("versions")
        data_version = versions.get("data") if isinstance(versions, dict) else None
        if isinstance(data_version, dict) and "manifest" in data_version:
            manifest = data_version.get("manifest")
            expected_digest = data_version.get("manifest_sha256")
            if not isinstance(manifest, Mapping):
                raise BacktestError("回测数据清单格式无效，拒绝读取可复现记录")
            # Records created before manifest hashing remain readable, but a
            # present digest is authoritative and must never be silently ignored.
            if expected_digest is not None:
                actual_digest = fingerprint_payload(manifest)
                if not isinstance(expected_digest, str) or actual_digest != expected_digest:
                    raise BacktestError("回测数据清单 SHA-256 校验失败，记录可能已被篡改")
                result = record.get("result")
                recorded_data_fingerprint = (
                    result.get("data_fingerprint") if isinstance(result, dict) else None
                )
                if (
                    isinstance(recorded_data_fingerprint, str)
                    and recorded_data_fingerprint
                    and recorded_data_fingerprint != actual_digest
                ):
                    raise BacktestError("回测数据清单与结果数据指纹不一致，拒绝读取")
        return record

    def read_external_input_artifact(self, run_id: str, field_name: str) -> tuple[bytes, dict]:
        """Load one retained CSV only after validating its manifest and content hash."""
        allowed_fields = {
            "factor_data_path", "security_status_path", "corporate_actions_path",
            "delisting_settlements_path", "security_reorganizations_path",
            "historical_price_limits_path", "historical_limit_rules_path",
            "industry_data_path", "historical_fee_schedule_path",
        }
        if field_name not in allowed_fields:
            raise BacktestError("不支持的回测外部输入字段")
        record = self.get_run(run_id)
        result = record.get("result")
        data_manifest = result.get("data_manifest") if isinstance(result, dict) else None
        external = data_manifest.get("external_csv_inputs") if isinstance(data_manifest, dict) else None
        item = external.get(field_name) if isinstance(external, dict) else None
        if not isinstance(item, dict):
            raise BacktestError("该回测任务没有保存此项外部输入工件")
        digest = item.get("sha256")
        size = item.get("size_bytes")
        artifact_ref = item.get("artifact_ref")
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or isinstance(size, bool) or not isinstance(size, int) or size < 0
                or artifact_ref != f"external_inputs/{digest}.csv"):
            raise BacktestError("回测外部输入工件引用无效，拒绝读取")
        artifact_root = (self.root / "artifacts").resolve()
        target = artifact_root / artifact_ref
        if target.is_symlink() or not target.resolve().is_relative_to(artifact_root):
            raise BacktestError("回测外部输入工件路径越界")
        # Only regular files are valid artifacts. In particular, do not open a
        # FIFO/device supplied in place of the content-addressed CSV.
        try:
            if not target.is_file() or target.stat().st_size != size:
                raise BacktestError("回测外部输入工件类型或大小与清单不一致")
            raw = target.read_bytes()
        except OSError as exc:
            raise BacktestError("回测外部输入工件缺失或不可读取") from exc
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise BacktestError("回测外部输入工件 SHA-256 校验失败")
        return raw, {"field_name": field_name, "sha256": digest, "size_bytes": size}

    @_registry_locked("run", "run_id")
    def update_run(self, run_id: str, *, status: str | None = None,
                   result: Mapping[str, Any] | None = None, error: str | None = None,
                   output_dir=None) -> dict:
        allowed = {"running", "completed", "failed", "cancelled"}
        if status is not None and status not in allowed:
            raise ValueError(f"不支持的任务状态：{status}")
        record = self.get_run(run_id)
        old_status = record.get("status")
        if old_status != "running":
            raise BacktestError(
                f"任务当前状态为 {old_status}，终态记录不可修改；必须先通过 start_resume 显式恢复"
            )
        if status is not None:
            record["status"] = status
        if result is not None:
            record["result"] = dict(result)
            input_fingerprint = (result or {}).get("input_fingerprint")
            quality_mode = (result or {}).get("data_quality_mode")
            pit_status = (result or {}).get("point_in_time_fundamentals_status")
            quality_passed = (result or {}).get("data_quality_passed") is True
            quality_evidence = {
                "status": (
                    "available" if quality_mode == "complete_passed" and quality_passed
                    and pit_status in {"available", "not_required"}
                    else "filtered_rows_only" if quality_mode == "passed_rows_only_filter"
                    else "unavailable"
                ),
                "mode": quality_mode,
                "data_quality_passed": quality_passed,
                "data_quality": (result or {}).get("data_quality_evidence"),
                "point_in_time_fundamentals": (result or {}).get("point_in_time_fundamentals"),
                "point_in_time_fundamentals_status": pit_status,
                "point_in_time_fundamentals_evidence": (result or {}).get("point_in_time_fundamentals_evidence"),
                "corporate_action_coverage": (result or {}).get("corporate_action_coverage"),
            }
            record["versions"] = build_version_manifest(
                record.get("config", {}), input_fingerprint=input_fingerprint,
                quality_evidence=quality_evidence,
            )
            data_manifest = (result or {}).get("data_manifest")
            if isinstance(data_manifest, Mapping):
                manifest_sha256 = fingerprint_payload(data_manifest)
                recorded_data_fingerprint = (result or {}).get("data_fingerprint")
                if (
                    isinstance(recorded_data_fingerprint, str)
                    and recorded_data_fingerprint
                    and recorded_data_fingerprint != manifest_sha256
                ):
                    raise BacktestError("回测数据清单与数据指纹不一致，拒绝登记可复现版本")
                record["versions"]["data"]["manifest"] = dict(data_manifest)
                record["versions"]["data"]["manifest_sha256"] = manifest_sha256
                from .versioning import refresh_pipeline_fingerprint
                refresh_pipeline_fingerprint(record["versions"])
            else:
                record["versions"]["data"]["manifest_status"] = "unavailable"
                record["versions"]["data"]["manifest_warning"] = (
                    "回测结果未提供逐项输入数据清单，不能完整审计数据来源"
                )
        if error is not None:
            record["error"] = str(error)[:4000]
        if output_dir is not None:
            record["output_dir"] = str(Path(output_dir).expanduser().resolve())
        record["updated_at"] = _utc_now()
        record["revision"] = int(record.get("revision", 0)) + 1
        if status in _FINALIZED:
            record["finished_at"] = _utc_now()
        _atomic_json(self._run_path(run_id), record)
        return record

    def list_runs(self, *, experiment_id=None, status=None, tags: Iterable[str] | None = None) -> list[dict]:
        required_tags = set(tags or [])
        records = []
        for path in self.runs_dir.glob("*.json"):
            # Reuse the same integrity gate as direct run-detail reads; list
            # responses also expose persisted data manifests to callers.
            record = self.get_run(path.stem)
            if experiment_id and record.get("experiment_id") != experiment_id:
                continue
            if status and record.get("status") != status:
                continue
            if not required_tags.issubset(set(record.get("tags", []))):
                continue
            records.append(record)
        return sorted(records, key=lambda item: (item.get("created_at", ""), item.get("run_id", "")), reverse=True)

    def list_experiments(self) -> list[dict]:
        records = [_read_json(path) for path in self.experiments_dir.glob("*.json")]
        return sorted(records, key=lambda item: item.get("created_at", ""), reverse=True)

    @_registry_locked("batch", "batch_id")
    def register_optimization_result(self, *, result: Mapping[str, Any], base_config,
                                     experiment_id: str, batch_id: str | None = None,
                                     tags=None, notes: str = "",
                                     owner_id: str | None = None) -> dict:
        """Register already-computed grid/holdout/walk-forward trials without rerunning them.

        Each trial becomes a comparable run record. The full optimizer result is
        retained in a separate batch JSON artifact for audit and report rebuilds.
        """
        if not isinstance(result, Mapping):
            raise TypeError("result 必须是优化结果 mapping")
        method = result.get("method")
        if method not in {"grid_search", "holdout", "walk_forward"}:
            raise ValueError("不支持的优化结果类型")
        batch_id = _safe_id(batch_id or uuid.uuid4().hex, "batch_id")
        _safe_id(experiment_id, "experiment_id")
        batch_path = self.optimization_batches_dir / f"{batch_id}.json"
        from dataclasses import asdict, is_dataclass
        if is_dataclass(base_config):
            base = asdict(base_config)
        elif isinstance(base_config, Mapping):
            base = dict(base_config)
        else:
            raise TypeError("base_config 必须是 BacktestConfig 或 mapping")
        base_fingerprint = config_snapshot(base_config)["sha256"]
        result_fingerprint = fingerprint_payload(result)
        strategy_name = base.get("strategy_name")
        strategy_identity = {"strategy_name": strategy_name}
        if strategy_name == "ml_stock_pool":
            strategy_params = base.get("strategy_params")
            strategy_params = strategy_params if isinstance(strategy_params, dict) else {}
            strategy_identity.update({
                "pool_id": strategy_params.get("pool_id"),
                "horizon": strategy_params.get("horizon", 5),
            })

        existing_batch = None
        if batch_path.exists():
            existing_payload = _read_json(batch_path)
            existing_batch = existing_payload.get("batch")
            if not isinstance(existing_batch, dict):
                raise BacktestError(f"优化批次记录格式无效：{batch_id}")
            if (
                existing_batch.get("batch_id") != batch_id
                or existing_batch.get("experiment_id") != experiment_id
                or existing_batch.get("method") != method
                or existing_batch.get("owner_id") != (str(owner_id) if owner_id is not None else None)
                or (
                    existing_batch.get("strategy_identity") is not None
                    and existing_batch.get("strategy_identity") != strategy_identity
                )
                or (
                    existing_batch.get("base_config_fingerprint") is not None
                    and existing_batch.get("base_config_fingerprint") != base_fingerprint
                )
                or (
                    existing_batch.get("result_fingerprint") is not None
                    and existing_batch.get("result_fingerprint") != result_fingerprint
                )
                or fingerprint_payload(existing_payload.get("result")) != result_fingerprint
            ):
                raise BacktestError(f"优化批次内容与历史记录不一致，拒绝恢复：{batch_id}")
            if existing_batch.get("registration_status") == "completed":
                return existing_batch
            if existing_batch.get("registration_status") != "registering":
                raise BacktestError(f"优化批次状态不可恢复：{batch_id}")
        else:
            self.ensure_experiment(experiment_id, tags=tags)

        records = list((existing_batch or {}).get("trial_records") or [])
        batch_created_at = (existing_batch or {}).get("created_at") or _utc_now()
        def persist_batch_progress(state="registering"):
            progress = {
                "schema_version": self.SCHEMA_VERSION,
                "batch_id": batch_id,
                "experiment_id": experiment_id,
                "method": method,
                "owner_id": str(owner_id) if owner_id is not None else None,
                "strategy_identity": strategy_identity,
                "created_at": batch_created_at,
                "registration_status": state,
                "base_config_fingerprint": base_fingerprint,
                "result_fingerprint": result_fingerprint,
                "trial_records": list(records),
            }
            _atomic_json(batch_path, {"batch": progress, "result": dict(result)})

        # A durable marker makes interrupted registrations visible instead of
        # leaving trial run records with no discoverable batch artifact.
        persist_batch_progress()

        def add_trial(*, trial, fold=None, kind="optimization_trial", period=None,
                      params=None, status="failed", metrics=None, score=None, error=None,
                      input_fingerprint=None):
            params = dict(params or {})
            config = dict(base)
            config["strategy_params"] = {**dict(config.get("strategy_params") or {}), **params}
            if period and len(period) == 2:
                config["start_date"], config["end_date"] = period
            config = json.loads(json.dumps(config, ensure_ascii=False, default=_json_default))
            run_meta = {
                "record_type": kind, "optimization_method": method,
                "owner_id": str(owner_id) if owner_id is not None else None,
                "batch_id": batch_id, "trial": trial, "fold": fold,
                "objective": result.get("objective"), "trial_status": status,
                "params": params, "period": list(period) if period else None,
                "score": score, "input_fingerprint": input_fingerprint,
            }
            # Persisted JSON normalizes dates and other supported values. Compare
            # retries against that same canonical representation, otherwise a
            # date-valued period differs from its ISO string after interruption.
            run_meta = json.loads(
                json.dumps(run_meta, ensure_ascii=False, default=_json_default)
            )
            batch_key = hashlib.sha256(batch_id.encode("utf-8")).hexdigest()[:12]
            rid = f"{batch_id[:20]}-{batch_key}-{fold or 0}-{trial}-{kind[:8]}"
            rid = _safe_id(rid[:80], "run_id")
            normalized_metrics = dict(metrics or {})
            normalized_metrics.update({"input_fingerprint": input_fingerprint,
                                       "optimization_method": method,
                                       "batch_id": batch_id, "trial": trial,
                                       "fold": fold, "params": params,
                                       "trial_status": status, "score": score})
            final_status = "failed" if status in {"failed", "interrupted"} else "completed"
            run_path = self._run_path(rid)
            if run_path.exists():
                existing_run = self.get_run(rid)
                existing_metadata = existing_run.get("metadata") or {}
                if (
                    existing_run.get("config_fingerprint") != config_snapshot(config)["sha256"]
                    or existing_run.get("experiment_id") != experiment_id
                    or any(existing_metadata.get(key) != value for key, value in run_meta.items())
                ):
                    raise BacktestError(f"优化试验记录与批次不匹配，拒绝覆盖：{rid}")
                if existing_run.get("status") == "running":
                    self.update_run(rid, status=final_status, result=normalized_metrics,
                                    error=error if error else None)
                elif (
                    existing_run.get("status") != final_status
                    or existing_run.get("result") != normalized_metrics
                    or existing_run.get("error") != (str(error)[:4000] if error else None)
                ):
                    raise BacktestError(f"优化试验终态记录不一致，拒绝覆盖：{rid}")
            else:
                self.create_run(
                    run_id=rid, config=config, experiment_id=experiment_id,
                    tags=tags, notes=notes, metadata=run_meta,
                )
                self.update_run(rid, status=final_status, result=normalized_metrics,
                                error=error if error else None)
            trial_record = {"run_id": rid, "trial": trial, "fold": fold,
                            "kind": kind, "status": status}
            if not any(item.get("run_id") == rid for item in records):
                records.append(trial_record)
            persist_batch_progress()

        def add_search(search, period, fold=None):
            for row in search.get("results", []):
                add_trial(trial=row.get("trial", len(records)+1), fold=fold,
                          period=period, params=row.get("params"),
                          status=row.get("status", "failed"), metrics=row,
                          score=row.get("score"), error=row.get("error"),
                          input_fingerprint=row.get("input_fingerprint"))

        if method == "grid_search":
            add_search(result, [base.get("start_date"), base.get("end_date")])
        elif method == "holdout":
            add_search(result.get("optimization") or {}, result.get("train_period"))
            test_metrics = result.get("test_metrics") or {}
            add_trial(trial=0, kind="holdout_validation", period=result.get("test_period"),
                      params=result.get("selected_params"), status="ok",
                      metrics=test_metrics, input_fingerprint=test_metrics.get("input_fingerprint"))
        else:
            for fold_data in result.get("folds", []):
                fold_no = fold_data.get("fold")
                add_search(fold_data.get("optimization") or {}, fold_data.get("train_period"), fold_no)
                if fold_data.get("status") == "ok":
                    test_metrics = fold_data.get("test_metrics") or {}
                    add_trial(trial=0, fold=fold_no, kind="walk_forward_oos",
                              period=fold_data.get("test_period"),
                              params=fold_data.get("selected_params"), status="ok",
                              metrics=test_metrics,
                              input_fingerprint=test_metrics.get("input_fingerprint"))
                elif fold_data.get("status") == "failed":
                    add_trial(trial=0, fold=fold_no, kind="walk_forward_oos",
                              period=fold_data.get("test_period"),
                              params=fold_data.get("selected_params"), status="failed",
                              metrics=fold_data.get("test_metrics"), error=fold_data.get("error"))

        batch = {
            "schema_version": self.SCHEMA_VERSION, "batch_id": batch_id,
            "experiment_id": experiment_id, "method": method,
            "strategy_identity": strategy_identity,
            "objective": result.get("objective"), "created_at": batch_created_at,
            "registration_status": "completed",
            "base_config_fingerprint": base_fingerprint,
            "result_fingerprint": result_fingerprint,
            "summary": {key: result.get(key) for key in (
                "total_combinations", "successful_runs", "failed_or_filtered_runs",
                "best_params", "best_metrics", "best_score", "fold_count",
                "successful_folds", "failed_folds", "oos_compounded_return",
                "oos_fold_metric_summary") if key in result},
            "trial_records": records,
            "warning": result.get("warning"),
        }
        _atomic_json(batch_path, {"batch": batch, "result": dict(result)})
        return batch

    def get_optimization_batch(self, batch_id: str) -> dict:
        path = self.optimization_batches_dir / f"{_safe_id(batch_id, 'batch_id')}.json"
        return _read_json(path)

    def list_optimization_batches(self, *, experiment_id=None) -> list[dict]:
        rows = []
        for path in self.optimization_batches_dir.glob("*.json"):
            payload = _read_json(path)
            batch = payload.get("batch", {})
            if experiment_id and batch.get("experiment_id") != experiment_id:
                continue
            rows.append(batch)
        return sorted(rows, key=lambda row: row.get("created_at", ""), reverse=True)

    def compare_runs(self, run_ids: Iterable[str]) -> dict:
        ids = list(run_ids)
        if len(ids) < 2 or len(ids) > 50 or len(set(ids)) != len(ids):
            raise ValueError("比较任务数必须为 2-50 个且不能重复")
        records = [self.get_run(run_id) for run_id in ids]
        metrics = ("total_return", "annualized_return", "max_drawdown", "sharpe_ratio",
                   "win_rate", "profit_loss_ratio", "final_equity", "trade_count")
        rows = []
        for record in records:
            result = record.get("result") or {}
            versions = record.get("versions") or {}
            row = {"run_id": record["run_id"], "status": record.get("status"),
                   "strategy_name": result.get("strategy_name") or record.get("config", {}).get("strategy_name"),
                   "config_fingerprint": record.get("config_fingerprint"),
                   "input_fingerprint": result.get("input_fingerprint"),
                   "strategy_code_version": (versions.get("strategy_code") or {}).get("version"),
                   "execution_code_version": (versions.get("execution_code") or {}).get("version"),
                   "parameter_version": (versions.get("parameters") or {}).get("version"),
                   "data_version": (versions.get("data") or {}).get("version")}
            row.update({metric: result.get(metric) for metric in metrics})
            rows.append(row)
        input_fingerprints = [(r.get("result") or {}).get("input_fingerprint") for r in records]
        same_input_data = (all(isinstance(value, str) and value for value in input_fingerprints)
                           and len(set(input_fingerprints)) == 1)
        code_versions = [((r.get("versions") or {}).get("strategy_code") or {}).get("version") for r in records]
        execution_versions = [((r.get("versions") or {}).get("execution_code") or {}).get("version") for r in records]
        parameter_versions = [((r.get("versions") or {}).get("parameters") or {}).get("version") for r in records]
        data_versions = [((r.get("versions") or {}).get("data") or {}).get("version") for r in records]
        return {"run_ids": ids, "same_config": len({r["config_fingerprint"] for r in records}) == 1,
                "same_input_data": same_input_data,
                "same_strategy_code": all(code_versions) and len(set(code_versions)) == 1,
                "same_execution_code": all(execution_versions) and len(set(execution_versions)) == 1,
                "same_parameters": all(parameter_versions) and len(set(parameter_versions)) == 1,
                "same_data_version": all(data_versions) and len(set(data_versions)) == 1,
                "rows": rows}

    def get_run_versions(self, run_id: str) -> dict:
        """Return code/parameter/data version identities for one registered run."""
        record = self.get_run(run_id)
        versions = record.get("versions") or {}
        if not versions:
            # Legacy records remain readable and are not assigned invented versions.
            return {"run_id": run_id, "status": "legacy_unversioned", "versions": None}
        return {"run_id": run_id, "status": "ok", "versions": versions}
    def audit_registry(self, *, strict: bool = False) -> dict:
        """Read-only deep consistency audit. Never repairs or writes records."""
        issues = []
        runs, experiments, batches = {}, {}, {}

        def issue(severity, code, **details):
            issues.append({"severity": severity, "code": code, **details})

        def load_dir(directory, kind, id_key, target):
            for path in sorted(directory.glob("*.json")):
                try:
                    record = _read_json(path)
                except Exception as exc:
                    issue("error", "invalid_json", record_type=kind,
                          file=path.name,
                          message=f"{type(exc).__name__}: {exc}")
                    continue
                rid = record.get(id_key)
                if not isinstance(rid, str) or not _ID_RE.fullmatch(rid):
                    issue("error", "invalid_record_id",
                          record_type=kind, file=path.name)
                    continue
                if rid != path.stem:
                    issue("error", "id_filename_mismatch",
                          record_type=kind, file=path.name,
                          record_id=rid, expected_id=path.stem)
                if rid in target:
                    issue("error", "duplicate_record_id",
                          record_type=kind, record_id=rid)
                else:
                    target[rid] = record

        load_dir(self.runs_dir, "run", "run_id", runs)
        load_dir(self.experiments_dir, "experiment",
                 "experiment_id", experiments)

        valid_status = {"running", "completed", "failed", "cancelled"}

        for rid, run in runs.items():
            if run.get("schema_version") != self.SCHEMA_VERSION:
                issue("warning", "run_schema_version_mismatch",
                      run_id=rid, schema_version=run.get("schema_version"))

            if run.get("status") not in valid_status:
                issue("error", "invalid_run_status", run_id=rid,
                      status=run.get("status"))

            for field in ("attempt", "revision"):
                value = run.get(field)
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    issue("error", "invalid_run_counter",
                          run_id=rid, field=field, value=value)

            tags = run.get("tags")
            if not isinstance(tags, list) or any(not isinstance(x, str) for x in tags):
                issue("error", "invalid_run_tags", run_id=rid)

            metadata = run.get("metadata")
            if not isinstance(metadata, dict):
                issue("error", "invalid_run_metadata", run_id=rid)
                metadata = {}

            if run.get("status") == "completed" and not isinstance(run.get("result"), dict):
                issue("warning", "completed_run_missing_result", run_id=rid)

            experiment_id = run.get("experiment_id")
            if experiment_id is not None:
                if not isinstance(experiment_id, str) or not _ID_RE.fullmatch(experiment_id):
                    issue("error", "invalid_run_experiment_id", run_id=rid)
                else:
                    exp = experiments.get(experiment_id)
                    if exp is None:
                        issue("error", "missing_experiment",
                              run_id=rid, experiment_id=experiment_id)
                    elif not isinstance(exp.get("run_ids"), list) or rid not in exp["run_ids"]:
                        issue("error", "missing_experiment_backlink",
                              run_id=rid, experiment_id=experiment_id)

            batch_id = metadata.get("batch_id")
            if batch_id is not None:
                if not isinstance(batch_id, str) or not _ID_RE.fullmatch(batch_id):
                    issue("error", "invalid_batch_id_in_run", run_id=rid)
                elif not (self.optimization_batches_dir / f"{batch_id}.json").is_file():
                    issue("warning", "missing_optimization_batch",
                          run_id=rid, batch_id=batch_id)

        for eid, exp in experiments.items():
            if exp.get("schema_version") != self.SCHEMA_VERSION:
                issue("warning", "experiment_schema_version_mismatch",
                      experiment_id=eid)

            run_ids = exp.get("run_ids")
            if not isinstance(run_ids, list):
                issue("error", "invalid_experiment_run_ids", experiment_id=eid)
                continue

            valid_ids = [x for x in run_ids if isinstance(x, str)]
            if len(valid_ids) != len(set(valid_ids)):
                issue("error", "duplicate_experiment_run_id", experiment_id=eid)

            for rid in run_ids:
                if not isinstance(rid, str):
                    issue("error", "invalid_experiment_run_id",
                          experiment_id=eid, run_id=repr(rid))
                    continue
                run = runs.get(rid)
                if run is None:
                    issue("error", "dangling_experiment_run",
                          experiment_id=eid, run_id=rid)
                elif run.get("experiment_id") != eid:
                    issue("error", "experiment_backlink_mismatch",
                          experiment_id=eid, run_id=rid)

        batch_trial_membership = {}

        for path in sorted(self.optimization_batches_dir.glob("*.json")):
            try:
                payload = _read_json(path)
            except Exception as exc:
                issue("error", "invalid_json", record_type="optimization_batch",
                      file=path.name,
                      message=f"{type(exc).__name__}: {exc}")
                continue

            batch = payload.get("batch")
            if not isinstance(batch, dict):
                issue("error", "missing_batch_payload", file=path.name)
                continue

            bid = batch.get("batch_id")
            if not isinstance(bid, str) or not _ID_RE.fullmatch(bid):
                issue("error", "invalid_batch_record_id", file=path.name)
                continue
            if bid != path.stem:
                issue("error", "id_filename_mismatch",
                      record_type="optimization_batch", file=path.name,
                      record_id=bid, expected_id=path.stem)
            if bid in batches:
                issue("error", "duplicate_record_id",
                      record_type="optimization_batch", batch_id=bid)
                continue
            batches[bid] = payload

            state = batch.get("registration_status")
            if state not in {"registering", "completed"}:
                issue("error", "invalid_batch_registration_status",
                      batch_id=bid, registration_status=state)
            elif state == "registering":
                issue("warning", "incomplete_batch_registration", batch_id=bid)

            if batch.get("method") not in {"grid_search", "holdout", "walk_forward"}:
                issue("error", "invalid_batch_method", batch_id=bid)

            eid = batch.get("experiment_id")
            if not isinstance(eid, str) or eid not in experiments:
                issue("error", "batch_missing_experiment",
                      batch_id=bid, experiment_id=eid)

            batch_result = payload.get("result")
            if not isinstance(batch_result, dict):
                issue("error", "missing_batch_result", batch_id=bid)
                batch_result = None
            else:
                try:
                    actual_fingerprint = fingerprint_payload(batch_result)
                except Exception as exc:
                    issue("error", "invalid_batch_result_fingerprint",
                          batch_id=bid, message=f"{type(exc).__name__}: {exc}")
                else:
                    if batch.get("registration_status") == "completed" and (
                        batch.get("result_fingerprint") != actual_fingerprint
                    ):
                        issue("error", "batch_result_fingerprint_mismatch",
                              batch_id=bid)

            records = batch.get("trial_records")
            if not isinstance(records, list):
                issue("error", "invalid_batch_trial_records", batch_id=bid)
                continue
            batch_trial_membership[bid] = {
                trial.get("run_id") for trial in records
                if isinstance(trial, dict) and isinstance(trial.get("run_id"), str)
            }

            expected_trial_count = None
            if batch_result is not None:
                if batch.get("method") == "grid_search":
                    search_rows = batch_result.get("results")
                    if isinstance(search_rows, list):
                        expected_trial_count = len(search_rows)
                elif batch.get("method") == "holdout":
                    search = batch_result.get("optimization")
                    search_rows = search.get("results") if isinstance(search, dict) else None
                    if isinstance(search_rows, list):
                        expected_trial_count = len(search_rows) + 1
                elif batch.get("method") == "walk_forward":
                    folds = batch_result.get("folds")
                    if isinstance(folds, list):
                        expected_trial_count = 0
                        for fold in folds:
                            if not isinstance(fold, dict):
                                expected_trial_count = None
                                break
                            search = fold.get("optimization")
                            search_rows = search.get("results") if isinstance(search, dict) else []
                            if not isinstance(search_rows, list):
                                expected_trial_count = None
                                break
                            expected_trial_count += len(search_rows)
                            if fold.get("status") in {"ok", "failed"}:
                                expected_trial_count += 1
            if (batch.get("registration_status") == "completed"
                    and expected_trial_count is not None
                    and len(records) != expected_trial_count):
                issue("error", "batch_trial_count_mismatch",
                      batch_id=bid, expected=expected_trial_count,
                      actual=len(records))

            seen = set()
            for trial in records:
                if not isinstance(trial, dict):
                    issue("error", "invalid_trial_record", batch_id=bid)
                    continue

                rid = trial.get("run_id")
                if not isinstance(rid, str) or not _ID_RE.fullmatch(rid):
                    issue("error", "trial_missing_or_invalid_run_id", batch_id=bid)
                    continue
                if rid in seen:
                    issue("error", "duplicate_batch_trial_run",
                          batch_id=bid, run_id=rid)
                    continue
                seen.add(rid)

                run = runs.get(rid)
                if run is None:
                    issue("error", "missing_trial_run", batch_id=bid, run_id=rid)
                    continue

                metadata = run.get("metadata")
                if not isinstance(metadata, dict) or metadata.get("batch_id") != bid:
                    issue("error", "trial_batch_link_mismatch",
                          batch_id=bid, run_id=rid)
                else:
                    for field, expected in (
                        ("trial", trial.get("trial")),
                        ("fold", trial.get("fold")),
                        ("record_type", trial.get("kind")),
                        ("trial_status", trial.get("status")),
                    ):
                        if metadata.get(field) != expected:
                            issue("error", "trial_metadata_mismatch",
                                  batch_id=bid, run_id=rid, field=field,
                                  expected=expected, actual=metadata.get(field))

                if run.get("experiment_id") != eid:
                    issue("error", "trial_experiment_link_mismatch",
                          batch_id=bid, run_id=rid)

                trial_status = trial.get("status")
                run_status = run.get("status")
                if trial_status in {"failed", "interrupted"} and run_status != "failed":
                    issue("error", "trial_run_status_mismatch",
                          batch_id=bid, run_id=rid,
                          trial_status=trial_status, run_status=run_status)
                elif trial_status in {"ok", "completed", "filtered_min_trades", "invalid_objective"} and run_status != "completed":
                    issue("error", "trial_run_status_mismatch",
                          batch_id=bid, run_id=rid,
                          trial_status=trial_status, run_status=run_status)
                elif trial_status not in {"ok", "completed", "filtered_min_trades", "invalid_objective", "failed", "interrupted"}:
                    issue("error", "invalid_batch_trial_status",
                          batch_id=bid, run_id=rid, trial_status=trial_status)

        # Check the reverse edge too: a run may point at a valid batch file
        # while being absent from that batch's authoritative trial manifest.
        for rid, run in runs.items():
            metadata = run.get("metadata")
            batch_id = metadata.get("batch_id") if isinstance(metadata, dict) else None
            payload = batches.get(batch_id) if isinstance(batch_id, str) else None
            if payload is None:
                continue
            batch = payload.get("batch") or {}
            if rid not in batch_trial_membership.get(batch_id, set()):
                state = batch.get("registration_status")
                issue(
                    "error" if state == "completed" else "warning",
                    "unlisted_batch_trial_run",
                    batch_id=batch_id,
                    run_id=rid,
                    registration_status=state,
                )

        errors = sum(x["severity"] == "error" for x in issues)
        warnings = sum(x["severity"] == "warning" for x in issues)
        strict_ok = errors == 0 and warnings == 0

        return {
            "ok": errors == 0,
            "strict_ok": strict_ok,
            "store": str(self.root),
            "summary": {
                "runs": len(runs),
                "experiments": len(experiments),
                "optimization_batches": len(batches),
                "errors": errors,
                "warnings": warnings,
            },
            "issues": issues,
            "recovery_hints": [
                "先备份整个任务注册目录，再处理错误记录。",
                "不要直接删除存在关联关系的 run 或 optimization batch。",
                "registering 批次应先核实对应任务是否已完成注册。",
                "本审计只读，不会自动修复或改写任何 JSON 文件。",
            ],
        }

