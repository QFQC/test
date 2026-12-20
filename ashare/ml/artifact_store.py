"""Immutable, content-verified storage for account-scoped model artifacts."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping

from ashare.config import PROJECT_ROOT
from ashare.ml.model_lifecycle import ModelLifecycleError


def _root() -> Path:
    configured = os.getenv("STOCK1_MODEL_DIR", "").strip()
    root = Path(configured).expanduser() if configured else PROJECT_ROOT / "data" / "models"
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink():
        raise ModelLifecycleError("模型目录不能是符号链接")
    return root.resolve()


def _identity(owner_id: str, pool_id: str, horizon_days: int, model_version: str) -> tuple[str, str]:
    owner = str(owner_id).strip()
    if not owner or not re.fullmatch(r"[a-f0-9]{16}", pool_id):
        raise ModelLifecycleError("模型工件账户或股票池标识无效")
    if isinstance(horizon_days, bool) or not isinstance(horizon_days, int) or not 1 <= horizon_days <= 60:
        raise ModelLifecycleError("模型预测周期无效")
    version = str(model_version).strip()
    if not version or len(version) > 120 or not re.fullmatch(r"[A-Za-z0-9_.-]+", version):
        raise ModelLifecycleError("模型版本标识无效")
    owner_key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
    return owner_key, version


def artifact_path(owner_id: str, pool_id: str, horizon_days: int, model_version: str) -> Path:
    owner_key, version = _identity(owner_id, pool_id, horizon_days, model_version)
    return _root() / "stock-pool-versions" / owner_key / pool_id / f"{horizon_days}d" / f"{version}.json"


def store_model_artifact(
    model: Mapping[str, Any], *, owner_id: str, pool_id: str, horizon_days: int,
) -> tuple[Path, str, str]:
    """Atomically create a new immutable artifact; never replace an existing version."""
    algorithm_version = str(model.get("model_version", ""))
    if not algorithm_version:
        raise ModelLifecycleError("模型算法版本不能为空")
    base_payload = json.dumps(dict(model), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    artifact_version = str(model.get("artifact_version") or (
        algorithm_version + "-" + hashlib.sha256(base_payload).hexdigest()[:16]
    ))
    target = artifact_path(owner_id, pool_id, horizon_days, artifact_version)
    if model.get("owner_id") is None or str(model["owner_id"]) != str(owner_id):
        raise ModelLifecycleError("模型账户归属与工件存储账户不一致")
    if model.get("stock_pool_id") != pool_id:
        raise ModelLifecycleError("模型股票池与工件存储股票池不一致")
    if model.get("horizon") != horizon_days:
        raise ModelLifecycleError("模型预测周期与工件存储周期不一致")
    document = dict(model)
    document["artifact_version"] = artifact_version
    payload = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    target.parent.mkdir(parents=True, exist_ok=True)
    resolved_parent = target.parent.resolve()
    if target.parent.is_symlink() or _root() not in (resolved_parent, *resolved_parent.parents):
        raise ModelLifecycleError("模型工件目录路径不安全")
    descriptor, temporary = tempfile.mkstemp(prefix=".model-", suffix=".tmp", dir=resolved_parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # link() is atomic and fails if target already exists, unlike replace().
        os.link(temporary, target)
        directory_fd = os.open(resolved_parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except FileExistsError as exc:
        # Identical content is an idempotent replay, not an overwrite. A
        # different payload under the same immutable version remains forbidden.
        try:
            existing_payload = target.read_bytes()
        except OSError:
            raise ModelLifecycleError("已存在的模型工件无法核验") from exc
        if existing_payload != payload:
            raise ModelLifecycleError("该模型版本工件已存在且内容不同，禁止覆盖") from exc
        return target, digest, artifact_version
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target, digest, artifact_version


def load_model_artifact(path: str | Path, expected_sha256: str) -> dict:
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        raise ModelLifecycleError("模型工件不存在或路径不安全")
    resolved = target.resolve()
    if _root() not in (resolved, *resolved.parents):
        raise ModelLifecycleError("模型工件路径超出模型根目录")
    payload = target.read_bytes()
    actual = hashlib.sha256(payload).hexdigest()
    if not re.fullmatch(r"[a-f0-9]{64}", str(expected_sha256)) or actual != expected_sha256:
        raise ModelLifecycleError("模型工件 SHA-256 校验失败")
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ModelLifecycleError("模型工件内容无效") from exc
    if not isinstance(value, dict):
        raise ModelLifecycleError("模型工件内容必须是 JSON 对象")
    return value
