"""Portable export/import for immutable external backtest input artifacts.

The bundle contains only explicitly allowlisted CSV inputs referenced by a
completed run's verified data manifest. Import verifies every byte before
installing it into a content-addressed artifact store.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
import zlib
from dataclasses import fields, is_dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Mapping

from .models import BacktestError

SCHEMA_VERSION = 1
MAX_INPUTS = 9
MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_BUNDLE_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
_ALLOWED_FIELDS = frozenset({
    "factor_data_path",
    "security_status_path",
    "corporate_actions_path",
    "delisting_settlements_path",
    "security_reorganizations_path",
    "historical_price_limits_path",
    "historical_limit_rules_path",
    "industry_data_path",
    "historical_fee_schedule_path",
})
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def _strict_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BacktestError("回测外部输入归档 JSON 包含重复字段")
        result[key] = value
    return result


def _safe_member(name: str) -> bool:
    if not isinstance(name, str) or not name or "\\" in name or name.startswith("/"):
        return False
    path = PurePosixPath(name)
    return not path.is_absolute() and all(part not in {"", ".", ".."} for part in path.parts)


def export_external_inputs(registry, run_id: str, destination: str | os.PathLike) -> dict:
    """Export one run's retained inputs into an atomic, portable ZIP bundle."""
    record = registry.get_run(run_id)
    result = record.get("result")
    manifest = result.get("data_manifest") if isinstance(result, dict) else None
    external = manifest.get("external_csv_inputs") if isinstance(manifest, dict) else None
    if not isinstance(external, dict):
        raise BacktestError("回测任务没有可导出的外部输入清单")
    if not 1 <= len(external) <= MAX_INPUTS:
        raise BacktestError("回测外部输入数量无效，拒绝导出")

    entries = []
    payloads = {}
    for field_name in sorted(external):
        if field_name not in _ALLOWED_FIELDS:
            raise BacktestError("回测外部输入清单包含不支持字段")
        raw, verified = registry.read_external_input_artifact(run_id, field_name)
        if len(raw) > MAX_INPUT_BYTES:
            raise BacktestError("单个回测外部输入超过可移植工件大小限制")
        digest = verified["sha256"]
        member = f"inputs/{field_name}/{digest}.csv"
        if not _safe_member(member) or member in payloads:
            raise BacktestError("回测外部输入归档路径无效")
        payloads[member] = raw
        entries.append({
            "field_name": field_name,
            "member": member,
            "sha256": digest,
            "size_bytes": len(raw),
        })
    if not entries or len(entries) > MAX_INPUTS:
        raise BacktestError("回测外部输入数量无效，拒绝导出")

    bundle_manifest = {
        "schema_version": SCHEMA_VERSION,
        "source_run_id": run_id,
        "inputs": entries,
    }
    manifest_bytes = json.dumps(
        bundle_manifest, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    destination_input = Path(destination).expanduser()
    if destination_input.is_symlink():
        raise BacktestError("回测外部输入导出目标不得是符号链接")
    destination = destination_input.resolve()
    if destination.exists() and not destination.is_file():
        raise BacktestError("回测外部输入导出目标必须是普通文件")
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent))
    os.close(fd)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.writestr("manifest.json", manifest_bytes)
            for member, raw in payloads.items():
                archive.writestr(member, raw)
        if Path(temporary).stat().st_size > MAX_BUNDLE_BYTES:
            raise BacktestError("回测外部输入归档超过大小限制")
        with open(temporary, "rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return {
        "path": str(destination),
        "source_run_id": run_id,
        "input_count": len(entries),
        "bundle_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
    }


def import_external_inputs(bundle_path: str | os.PathLike, artifact_root: str | os.PathLike) -> dict:
    """Verify a portable bundle and install artifacts; return config path mapping."""
    bundle_input = Path(bundle_path).expanduser()
    if bundle_input.is_symlink():
        raise BacktestError("回测外部输入归档不得通过符号链接读取")
    if not bundle_input.is_file():
        raise BacktestError("回测外部输入归档必须是普通文件")
    bundle_path = bundle_input.resolve()
    if bundle_path.stat().st_size > MAX_BUNDLE_BYTES:
        raise BacktestError("回测外部输入归档缺失或超过大小限制")
    artifact_root = Path(artifact_root).expanduser().resolve()
    target_root = artifact_root / "external_inputs"

    # Validate the complete archive before creating or modifying the target store.
    descriptor = -1
    try:
        if not hasattr(os, "O_NOFOLLOW"):
            raise BacktestError("当前平台不支持安全打开回测外部输入归档")
        descriptor = os.open(
            bundle_input, os.O_RDONLY | os.O_NOFOLLOW
        )
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise BacktestError("回测外部输入归档必须是普通文件")
        if metadata.st_size > MAX_BUNDLE_BYTES:
            raise BacktestError("回测外部输入归档超过大小限制")
        with os.fdopen(descriptor, "rb") as bundle_stream:
            descriptor = -1
            with zipfile.ZipFile(bundle_stream, "r") as archive:
                infos = archive.infolist()
                names = [item.filename for item in infos]
                if len(infos) > MAX_INPUTS + 1:
                    raise BacktestError("回测外部输入归档成员数量超过限制")
                if len(names) != len(set(names)) or "manifest.json" not in names:
                    raise BacktestError("回测外部输入归档目录重复或缺少清单")
                if any(not _safe_member(name) for name in names):
                    raise BacktestError("回测外部输入归档包含非法路径")
                if any(item.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                       for item in infos):
                    raise BacktestError("回测外部输入归档使用不支持的压缩算法")
                if any(item.flag_bits & 0x1 for item in infos):
                    raise BacktestError("回测外部输入归档不允许加密成员")
                member_types = [(item.external_attr >> 16) & 0o170000 for item in infos]
                if any(kind == 0o120000 for kind in member_types):
                    raise BacktestError("回测外部输入归档不允许符号链接")
                if any(kind not in {0, 0o100000} for kind in member_types):
                    raise BacktestError("回测外部输入归档不允许特殊文件类型")
                if sum(item.file_size for item in infos) > MAX_BUNDLE_BYTES:
                    raise BacktestError("回测外部输入归档解压大小超过限制")
                manifest_info = archive.getinfo("manifest.json")
                if manifest_info.file_size > MAX_MANIFEST_BYTES:
                    raise BacktestError("回测外部输入归档清单超过大小限制")
                manifest_raw = archive.read("manifest.json")
                manifest = json.loads(manifest_raw.decode("utf-8"), object_pairs_hook=_strict_json_object)
                if not isinstance(manifest, dict) or set(manifest) != {"schema_version", "source_run_id", "inputs"}:
                    raise BacktestError("回测外部输入归档清单字段集合无效")
                if (
                    type(manifest.get("schema_version")) is not int
                    or manifest.get("schema_version") != SCHEMA_VERSION
                    or not isinstance(manifest.get("source_run_id"), str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", manifest["source_run_id"])
                ):
                    raise BacktestError("回测外部输入归档版本或来源任务标识无效")
                entries = manifest.get("inputs")
                if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_INPUTS:
                    raise BacktestError("回测外部输入归档清单数量无效")
                expected_members = {"manifest.json"}
                verified = {}
                for item in entries:
                    if not isinstance(item, dict) or set(item) != {"field_name", "member", "sha256", "size_bytes"}:
                        raise BacktestError("回测外部输入归档清单格式无效")
                    field_name, member = item["field_name"], item["member"]
                    digest, size = item["sha256"], item["size_bytes"]
                    if not isinstance(field_name, str) or field_name not in _ALLOWED_FIELDS or field_name in verified:
                        raise BacktestError("回测外部输入归档字段重复或不受支持")
                    if not isinstance(member, str):
                        raise BacktestError("回测外部输入归档成员名称无效")
                    if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
                        raise BacktestError("回测外部输入归档摘要格式无效")
                    if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_INPUT_BYTES:
                        raise BacktestError("回测外部输入归档大小无效")
                    expected_member = f"inputs/{field_name}/{digest}.csv"
                    if member != expected_member or member not in names:
                        raise BacktestError("回测外部输入归档成员引用无效")
                    expected_members.add(member)
                    raw = archive.read(member)
                    if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
                        raise BacktestError("回测外部输入归档内容校验失败")
                    verified[field_name] = (digest, raw)
                if set(names) != expected_members:
                    raise BacktestError("回测外部输入归档包含未声明文件")
    except BacktestError:
        raise
    except (OSError, RuntimeError, RecursionError, zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError, ValueError, KeyError, EOFError, zlib.error, NotImplementedError) as exc:
        raise BacktestError("回测外部输入归档损坏或不可读取") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)

    # Preflight every destination before installing any new object. A corrupt
    # pre-existing object must not leave earlier members partially imported.
    if target_root.is_symlink():
        raise BacktestError("回测外部输入目标目录不得是符号链接")
    if target_root.exists() and not target_root.is_dir():
        raise BacktestError("回测外部输入目标路径必须是目录")
    paths = {}
    pending = []
    for field_name, (digest, raw) in verified.items():
        target = target_root / f"{digest}.csv"
        if target.is_symlink() or not target.resolve().is_relative_to(target_root):
            raise BacktestError("回测外部输入目标路径越界")
        if target.exists():
            if not target.is_file():
                raise BacktestError("回测外部输入目标工件必须是普通文件")
            if not _matches_content_addressed_file(target, len(raw), digest):
                raise BacktestError("目标环境已存在损坏的同名内容寻址工件")
        else:
            pending.append((field_name, digest, raw, target))
        paths[field_name] = str(target)

    if pending:
        target_root.mkdir(parents=True, exist_ok=True)
        if target_root.is_symlink() or not target_root.is_dir():
            raise BacktestError("回测外部输入目标目录无效")
    installed = []
    try:
        for field_name, digest, raw, target in pending:
            fd, temporary = tempfile.mkstemp(prefix=f".{digest}.", suffix=".tmp", dir=str(target_root))
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                # Never replace a concurrently-created immutable content address.
                try:
                    os.link(temporary, target)
                    installed.append(target)
                except FileExistsError:
                    if not _matches_content_addressed_file(target, len(raw), digest):
                        raise BacktestError("并发导入的同名内容寻址工件校验失败")
            finally:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
    except Exception:
        # Roll back only links created by this import; never remove a concurrent
        # or pre-existing content-addressed object.
        for target in reversed(installed):
            try:
                target.unlink()
            except OSError:
                pass
        raise
    return paths


def _matches_content_addressed_file(path: Path, expected_size: int, digest: str) -> bool:
    """Verify an immutable object through a no-follow descriptor and bounded read."""
    if (isinstance(expected_size, bool) or not isinstance(expected_size, int)
            or not 0 <= expected_size <= MAX_INPUT_BYTES
            or not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest)):
        return False
    descriptor = -1
    try:
        # Without O_NOFOLLOW, a descriptor-based open would still follow a
        # final-component symlink. Refuse verification rather than weakening
        # the immutable-artifact guarantee on unsupported platforms.
        if not hasattr(os, "O_NOFOLLOW"):
            return False
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != expected_size:
            return False
        digest_state = hashlib.sha256()
        total = 0
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            while True:
                chunk = stream.read(min(1024 * 1024, expected_size + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > expected_size:
                    return False
                digest_state.update(chunk)
        return total == expected_size and digest_state.hexdigest() == digest
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return False
        raise BacktestError("目标环境已有外部输入工件无法读取") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def apply_external_inputs_to_config(config, imported_paths: Mapping[str, str]):
    """Return a validated copy of a BacktestConfig with imported inputs injected."""
    if not is_dataclass(config) or isinstance(config, type):
        raise BacktestError("回测配置必须是 dataclass 实例")
    if not isinstance(imported_paths, Mapping) or not imported_paths:
        raise BacktestError("导入的回测外部输入路径不能为空")
    allowed = _ALLOWED_FIELDS.intersection({item.name for item in fields(config)})
    if set(imported_paths) - allowed:
        raise BacktestError("导入的回测外部输入字段与配置不匹配")
    verified_paths = {}
    for field_name, raw_path in imported_paths.items():
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise BacktestError("导入的回测外部输入文件不存在")
        path = Path(raw_path).expanduser()
        digest = path.stem
        if path.suffix != ".csv" or not _DIGEST_RE.fullmatch(digest):
            raise BacktestError("导入的回测外部输入文件名缺少内容摘要")
        try:
            # Open without following a final-component symlink, then validate
            # the opened descriptor rather than trusting a prior path check.
            if not hasattr(os, "O_NOFOLLOW"):
                raise BacktestError("当前平台不支持安全打开回测外部输入工件")
            flags = os.O_RDONLY | os.O_NOFOLLOW
            descriptor = os.open(path, flags)
            try:
                metadata = os.fstat(descriptor)
                if not stat.S_ISREG(metadata.st_mode):
                    raise BacktestError("导入的回测外部输入文件必须是普通文件")
                if metadata.st_size > MAX_INPUT_BYTES:
                    raise BacktestError("导入的回测外部输入超过单文件大小限制")
                with os.fdopen(descriptor, "rb") as stream:
                    descriptor = -1
                    raw = stream.read(MAX_INPUT_BYTES + 1)
                if len(raw) > MAX_INPUT_BYTES:
                    raise BacktestError("导入的回测外部输入超过单文件大小限制")
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
        except BacktestError:
            raise
        except OSError as exc:
            raise BacktestError("导入的回测外部输入文件无法读取或不是普通文件") from exc
        if hashlib.sha256(raw).hexdigest() != digest:
            raise BacktestError("导入的回测外部输入文件摘要校验失败")
        verified_paths[field_name] = str(path)
    try:
        return replace(config, **verified_paths)
    except (TypeError, ValueError) as exc:
        raise BacktestError("导入的回测外部输入无法应用到当前配置") from exc
