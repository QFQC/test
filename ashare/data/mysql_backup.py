"""Verified MySQL logical backups for production deployments."""
from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from ashare.data.backup_manifest import verify_backup_manifest


def _private(path: Path) -> None:
    if os.name != "nt":
        os.chmod(path, 0o600)


def _fsync_dir(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _verify_gzip(path: Path) -> dict:
    digest = hashlib.sha256()
    size = 0
    try:
        with gzip.open(path, "rb") as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
    except (OSError, EOFError) as exc:
        raise RuntimeError("MySQL 压缩备份完整性检查失败") from exc
    if size <= 0:
        raise RuntimeError("MySQL 备份文件为空")
    return {"sha256": digest.hexdigest(), "uncompressed_bytes": size}


def _write_manifest(backup: Path, digest: str) -> Path:
    manifest = backup.with_name(backup.name + ".sha256")
    with manifest.open("x", encoding="ascii", newline="\n") as stream:
        stream.write(f"{digest}  {backup.name}\n")
        stream.flush()
        os.fsync(stream.fileno())
    _private(manifest)
    return manifest


def _publish_pair(staged_backup: Path, staged_manifest: Path,
                  backup: Path, manifest: Path) -> None:
    if os.path.lexists(backup) or os.path.lexists(manifest):
        raise FileExistsError(f"MySQL 备份目标已存在：{backup.name}")
    os.link(staged_backup, backup)
    staged_backup.unlink()
    os.link(staged_manifest, manifest)
    staged_manifest.unlink()
    _fsync_dir(backup.parent)


def _prune(directory: Path, prefix: str, cutoff: float) -> int:
    removed = 0
    for candidate in directory.glob(f"{prefix}_backup_*.sql.gz"):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            if candidate.stat().st_mtime >= cutoff:
                continue
            manifest = candidate.with_name(candidate.name + ".sha256")
            check = verify_backup_manifest(candidate, manifest)
            if not check.get("valid"):
                continue
            _verify_gzip(candidate)
            candidate.unlink()
            manifest.unlink()
            removed += 1
        except (OSError, RuntimeError, ValueError):
            # Preserve any backup that cannot be positively verified.
            continue
    return removed


def backup_mysql_database(database_url: str, backup_dir: str | Path, *,
                          export_dir: str | Path | None = None,
                          retention_days: int = 30,
                          min_free_bytes: int = 64 * 1024 * 1024) -> dict:
    """Create, verify, export and prune a compressed MySQL logical backup."""
    url = make_url(database_url)
    if url.get_backend_name() != "mysql":
        raise ValueError("生产数据库备份只支持 MySQL")
    if not url.database:
        raise ValueError("MySQL URL 必须指定数据库名")
    executable = shutil.which("mysqldump")
    if not executable:
        raise RuntimeError("生产镜像缺少 mysqldump；请安装 MySQL client 工具")

    local_input = Path(backup_dir).expanduser()
    if local_input.is_symlink():
        raise RuntimeError("MySQL 本地备份目录不能是符号链接")
    local = local_input.resolve()
    local.mkdir(parents=True, exist_ok=True)

    export = None
    if export_dir is not None:
        export_input = Path(export_dir).expanduser()
        if export_input.is_symlink():
            raise RuntimeError("MySQL 外部备份目录不能是符号链接")
        export = export_input.resolve()
        if export == local:
            raise ValueError("MySQL 备份导出目录必须与本地备份目录不同")
        export.mkdir(parents=True, exist_ok=True)

    for label, directory in (("local", local), ("export", export)):
        if directory is None:
            continue
        if shutil.disk_usage(directory).free < min_free_bytes:
            raise RuntimeError(f"MySQL {label} 备份目录剩余空间低于安全阈值")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    prefix = url.database.replace("/", "_")
    filename = f"{prefix}_backup_{stamp}.sql.gz"
    backup = local / filename
    manifest = local / (filename + ".sha256")

    command = [executable, "--single-transaction", "--quick",
               "--routines", "--triggers", "--events", "--hex-blob",
               "--default-character-set=utf8mb4"]
    if url.host:
        command.extend(["--host", url.host])
    if url.port:
        command.extend(["--port", str(url.port)])
    if url.username:
        command.extend(["--user", url.username])
    if url.query.get("unix_socket"):
        command.extend(["--socket", str(url.query["unix_socket"])])
    command.extend(["--databases", url.database])

    environment = os.environ.copy()
    if url.password:
        environment["MYSQL_PWD"] = url.password
    environment["MYSQL_HISTFILE"] = os.devnull

    with tempfile.TemporaryDirectory(prefix=".stock1-mysql-backup-", dir=str(local)) as stage:
        stage_dir = Path(stage)
        staged_backup = stage_dir / filename
        staged_manifest = stage_dir / (filename + ".sha256")
        with gzip.open(staged_backup, "wb", compresslevel=6) as compressed:
            with tempfile.TemporaryFile() as error_stream:
                process = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=error_stream,
                    env=environment,
                )
                assert process.stdout is not None
                shutil.copyfileobj(process.stdout, compressed, length=1024 * 1024)
                process.stdout.close()
                return_code = process.wait()
                if return_code != 0:
                    raise RuntimeError(f"mysqldump 执行失败，退出码 {return_code}")
        _private(staged_backup)
        verified = _verify_gzip(staged_backup)
        with staged_backup.open("rb") as stream:
            file_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        _write_manifest(staged_backup, file_digest)
        _publish_pair(staged_backup, staged_manifest, backup, manifest)

    exported = None
    exported_digest = None
    if export is not None:
        exported = export / filename
        exported_manifest = export / (filename + ".sha256")
        with tempfile.TemporaryDirectory(prefix=".stock1-mysql-export-", dir=str(export)) as stage:
            staged_copy = Path(stage) / filename
            staged_copy_manifest = Path(stage) / (filename + ".sha256")
            shutil.copy2(backup, staged_copy)
            _private(staged_copy)
            copied = _verify_gzip(staged_copy)
            with staged_copy.open("rb") as stream:
                exported_digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if exported_digest != file_digest or copied["sha256"] != verified["sha256"]:
                raise RuntimeError("MySQL 外部备份校验失败")
            _write_manifest(staged_copy, exported_digest)
            _publish_pair(staged_copy, staged_copy_manifest, exported, exported_manifest)

    cutoff = __import__("time").time() - retention_days * 86400
    removed = _prune(local, prefix, cutoff)
    exported_removed = _prune(export, prefix, cutoff) if export is not None else 0
    return {
        "status": "completed",
        "database": url.database,
        "backup_path": str(backup),
        "sha256": file_digest,
        "uncompressed_bytes": verified["uncompressed_bytes"],
        "size_bytes": backup.stat().st_size,
        "exported_backup_path": str(exported) if exported else None,
        "exported_sha256": exported_digest,
        "retention_days": retention_days,
        "local_removed": removed,
        "exported_removed": exported_removed,
        "format": "mysql-logical-sql-gzip",
    }
