"""Offline-safe SQLite backup, verification, and restore utilities.

Restore must only be run while the application is stopped. The utility never
creates a missing source database and verifies every recovery point before use.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from ashare.data.backup_manifest import _open_private_regular_file


def _fsync_directory(directory: str | Path) -> bool:
    """Persist directory-entry updates after atomic publication on POSIX."""
    if os.name == "nt":
        return False
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(str(Path(directory)), flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return True


def _restrict_file_permissions(path: str | Path) -> None:
    """Restrict database and manifest artifacts to the owning account on POSIX."""
    if os.name != "nt":
        os.chmod(Path(path), 0o600)


def verify_database(path: str | Path) -> dict:
    """Return SQLite integrity and foreign-key diagnostics for an existing DB."""
    database_input = Path(path).expanduser()
    if database_input.is_symlink():
        raise RuntimeError("待校验数据库不能是符号链接")
    database = database_input.resolve()
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在：{database}")

    connection = sqlite3.connect(str(database), timeout=30)
    try:
        integrity_rows = connection.execute("PRAGMA integrity_check").fetchall()
        foreign_key_rows = connection.execute("PRAGMA foreign_key_check").fetchall()
        integrity = [row[0] for row in integrity_rows]
        if integrity != ["ok"]:
            raise RuntimeError(f"SQLite integrity_check 未通过：{integrity!r}")
        if foreign_key_rows:
            raise RuntimeError(
                f"SQLite foreign_key_check 发现 {len(foreign_key_rows)} 条问题："
                f"{foreign_key_rows[:10]!r}"
            )
        return {
            "path": str(database),
            "integrity": "ok",
            "foreign_key_violations": 0,
            "size_bytes": database.stat().st_size,
        }
    finally:
        connection.close()


def _online_copy(source_path: Path, destination_path: Path) -> None:
    """Copy a live SQLite snapshot using SQLite's online backup API."""
    source = sqlite3.connect(str(source_path), timeout=30)
    destination = sqlite3.connect(str(destination_path), timeout=30)
    try:
        source.backup(destination)
        result = destination.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"备份完整性检查失败：{result!r}")
    except Exception:
        destination.close()
        source.close()
        destination_path.unlink(missing_ok=True)
        raise
    else:
        destination.close()
        source.close()


def backup_database(
    source_path: str | Path,
    backup_dir: str | Path | None = None,
) -> Path:
    """Create a timestamped, integrity-checked SQLite backup."""
    source_input = Path(source_path).expanduser()
    if source_input.is_symlink():
        raise RuntimeError("数据库备份源不能是符号链接")
    source = source_input.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{source}")
    destination_dir_input = (
        Path(backup_dir).expanduser()
        if backup_dir is not None
        else source.parent / "backups"
    )
    if destination_dir_input.is_symlink():
        raise RuntimeError("备份目标目录不能是符号链接")
    destination_dir = destination_dir_input.resolve()
    destination_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    destination = destination_dir / f"{source.stem}_backup_{stamp}.db"
    manifest = destination.with_name(destination.name + ".sha256")

    import tempfile

    # Stage on the destination filesystem, then publish with hard links.
    # os.link is atomic and fails if the final name already exists, so a
    # process crash cannot leave empty reservation files that block recovery.
    with tempfile.TemporaryDirectory(
        prefix=".stock1-backup-stage-", dir=str(destination_dir)
    ) as staging_directory:
        temporary = Path(staging_directory) / destination.name
        manifest_temporary = Path(staging_directory) / (destination.name + ".sha256")
        try:
            _online_copy(source, temporary)
            _restrict_file_permissions(temporary)
            verify_database(temporary)

            with temporary.open("rb+") as stream:
                stream.flush()
                os.fsync(stream.fileno())
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            with manifest_temporary.open(
                "w", encoding="ascii", newline="\n"
            ) as stream:
                stream.write(f"{digest}  {destination.name}\n")
                stream.flush()
                os.fsync(stream.fileno())
            _restrict_file_permissions(manifest_temporary)

            # Hard-link publication is same-filesystem (staging is created
            # inside destination_dir), atomic, and never replaces an existing
            # recovery point. Publish the manifest only after the DB link.
            os.link(temporary, destination)
            # Drop the staging hard link immediately so readers enforcing
            # single-link artifacts do not reject the published backup.
            temporary.unlink()
            os.link(manifest_temporary, manifest)
            manifest_temporary.unlink()
            _fsync_directory(destination_dir)
        except Exception:
            # Do not unlink published names after a failure. A path identity
            # check followed by unlink is itself racy: another process could
            # replace the name between those operations. Preserve any partial
            # publication as an orphan for operator review; without its
            # adjacent manifest it is not an eligible verified recovery point.
            raise
    return destination


def verify_backup_manifest(backup_path: str | Path) -> dict | None:
    """Verify an adjacent SHA-256 manifest when one is present."""
    backup = Path(backup_path).expanduser().absolute()
    if backup.is_symlink():
        raise RuntimeError("备份文件不能是符号链接")
    try:
        backup_stream = _open_private_regular_file(backup)
    except FileNotFoundError as exc:
        raise FileNotFoundError("备份文件不存在或不是普通文件") from exc
    except OSError as exc:
        raise RuntimeError("备份文件必须是普通文件且仅有一个硬链接") from exc

    with backup_stream:
        manifest = backup.with_name(backup.name + ".sha256")
        # Preserve the legacy-backup distinction, but never mistake a dangling
        # symlink or an unsafe manifest object for an absent manifest.
        if manifest.is_symlink():
            raise RuntimeError(f"备份校验清单不能是符号链接：{manifest}")
        if not manifest.exists():
            return None

        try:
            with _open_private_regular_file(manifest) as stream:
                content = stream.read().decode("ascii")
        except (OSError, UnicodeError) as exc:
            raise RuntimeError(
                f"备份校验清单必须是仅一个硬链接的普通文件且可读取：{manifest}"
            ) from exc

        # The generated format is one SHA-256 digest, exactly two spaces, and the
        # bound filename. Accept one optional sha256sum binary marker, never an
        # arbitrary run of '*' or additional lines/whitespace.
        if content.endswith("\n"):
            content = content[:-1]
        if "\n" in content or "\r" in content:
            raise RuntimeError(f"备份校验清单格式无效：{manifest}")
        parts = content.split("  ")
        if (
            len(parts) != 2
            or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[0])
            or parts[1] not in (backup.name, f"*{backup.name}")
        ):
            raise RuntimeError(f"备份校验清单格式无效：{manifest}")
        expected_hash = parts[0]

        backup_stream.seek(0)
        actual_hash = hashlib.file_digest(backup_stream, "sha256").hexdigest()
        if not hmac.compare_digest(actual_hash, expected_hash.lower()):
            raise RuntimeError(f"备份 SHA-256 校验失败：{backup}")

        return {
            "manifest": str(manifest),
            "sha256": actual_hash,
            "verified": True,
        }



def _stage_verified_backup(
    backup: Path, manifest_result: dict | None, staging_directory: str | Path
) -> Path:
    """Copy the pinned source descriptor into private staging and verify its digest."""
    if manifest_result is not None and (
        not isinstance(manifest_result, dict)
        or manifest_result.get("verified") is not True
        or not isinstance(manifest_result.get("sha256"), str)
        or len(manifest_result["sha256"]) != 64
    ):
        raise RuntimeError("备份 SHA-256 校验清单无效，拒绝使用")
    staged_backup = Path(staging_directory) / "verified-source.db"
    with _open_private_regular_file(backup) as source_stream:
        with staged_backup.open("xb") as staged_stream:
            shutil.copyfileobj(source_stream, staged_stream)
            staged_stream.flush()
            os.fsync(staged_stream.fileno())

    with staged_backup.open("rb") as staged_stream:
        staged_digest = hashlib.file_digest(staged_stream, "sha256").hexdigest()
    if manifest_result is not None and not hmac.compare_digest(
        staged_digest, manifest_result["sha256"]
    ):
        raise RuntimeError("备份文件在校验后发生变化，拒绝恢复")
    verify_database(staged_backup)
    return staged_backup


def verify_backup_snapshot(backup_path: str | Path) -> dict:
    """Verify manifest and SQLite integrity against one pinned staged snapshot.

    The source path is opened and copied into a private directory; the staged
    digest must still match the already-verified manifest before SQLite opens
    the staged copy. This prevents a path replacement between checksum and
    integrity verification from producing a false-positive result.
    """
    backup = Path(backup_path).expanduser().absolute()
    try:
        manifest_result = verify_backup_manifest(backup)
    except Exception as exc:
        return {
            "manifest_valid": False,
            "reason": "manifest_invalid",
            "manifest_exception_type": type(exc).__name__,
        }

    if manifest_result is None:
        return {
            "manifest_valid": False,
            "reason": "manifest_missing",
        }
    if manifest_result.get("verified") is not True:
        return {
            "manifest_valid": False,
            "reason": manifest_result.get("reason") or "manifest_invalid",
        }

    import tempfile

    try:
        # The source may be mounted read-only by the API container; stage
        # on the runtime's private temporary filesystem, not beside the backup.
        with tempfile.TemporaryDirectory(
            prefix=".stock1-verify-backup-"
        ) as staging_directory:
            staged_backup = _stage_verified_backup(
                backup, manifest_result, staging_directory
            )
            sqlite_verification = verify_database(staged_backup)
    except Exception as exc:
        # A SQLite DatabaseError indicates that the staged artifact could not
        # be read as a valid database. Other failures (for example ENOSPC,
        # permission errors or unavailable temp storage) mean verification was
        # not completed; they are not evidence that the backup is corrupt.
        return {
            "manifest_valid": True,
            "reason": "snapshot_verification_failed",
            "sqlite_integrity": (
                "failed"
                if isinstance(exc, RuntimeError)
                or (
                    isinstance(exc, sqlite3.DatabaseError)
                    and any(
                        marker in str(exc).lower()
                        for marker in (
                            "file is not a database",
                            "database disk image is malformed",
                            "malformed database schema",
                        )
                    )
                )
                else None
            ),
            "sqlite_exception_type": type(exc).__name__,
        }

    return {
        "manifest_valid": True,
        "reason": None,
        "sha256": manifest_result["sha256"],
        "sqlite_integrity": sqlite_verification.get("integrity", "ok"),
        "foreign_key_violations": sqlite_verification.get(
            "foreign_key_violations", 0
        ),
    }


def _validate_restore_target_sidecars(target: Path) -> None:
    """Reject unsafe or non-empty SQLite sidecars before replacing a database."""
    for suffix, label in (
        ("-wal", "WAL"),
        ("-shm", "SQLite WAL 共享内存"),
        ("-journal", "SQLite rollback journal"),
    ):
        sidecar = Path(str(target) + suffix)
        if sidecar.is_symlink():
            raise RuntimeError(
                f"检测到 {label} 符号链接：{sidecar}。"
                "请先停止所有数据库进程并完成检查。"
            )
        if sidecar.exists():
            if not sidecar.is_file():
                raise RuntimeError(
                    f"检测到非普通文件 SQLite sidecar：{sidecar}。"
                    "请先停止所有数据库进程并完成检查。"
                )
            if sidecar.stat().st_size:
                raise RuntimeError(
                    f"检测到非空 {label} 文件：{sidecar}。"
                    "请先停止所有数据库进程并完成检查。"
                )


def restore_database(
    backup_path: str | Path,
    target_path: str | Path,
    *,
    confirm: bool = False,
    allow_legacy_unverified: bool = False,
) -> Path:
    """Restore a verified backup atomically, preserving the current target first."""
    if not confirm:
        raise ValueError("恢复操作必须显式传入 confirm=True")
    backup_input = Path(backup_path).expanduser()
    target_input = Path(target_path).expanduser()
    if backup_input.is_symlink():
        raise ValueError("恢复备份不能是符号链接")
    if target_input.is_symlink():
        raise ValueError("恢复目标不能是符号链接")
    backup = backup_input.resolve()
    target = target_input.resolve()
    if not backup.is_file():
        raise FileNotFoundError(f"备份文件不存在：{backup}")
    if backup == target:
        raise ValueError("备份文件与目标数据库不能是同一个文件")
    manifest_result = verify_backup_manifest(backup)
    if manifest_result is None and not allow_legacy_unverified:
        raise RuntimeError(
            "备份缺少 SHA-256 校验清单；如确需恢复旧版备份，"
            "必须显式启用 allow_legacy_unverified。"
        )
    if manifest_result is not None and manifest_result.get("verified") is not True:
        raise RuntimeError(
            "备份 SHA-256 校验失败："
            + str(manifest_result.get("reason") or "manifest_invalid")
        )
    target.parent.mkdir(parents=True, exist_ok=True)

    # Pin the exact backup bytes that will be restored. Manifest verification
    # and SQLite checks must not be followed by another path-based open of the
    # untrusted source: an attacker could replace that path between operations.
    import tempfile

    with tempfile.TemporaryDirectory(
        prefix=".stock1-restore-source-", dir=str(target.parent)
    ) as staging_directory:
        staged_backup = _stage_verified_backup(
            backup, manifest_result, staging_directory
        )

        # Validate before preserving the current target, then revalidate just
        # before publication to catch sidecars created during staging.
        _validate_restore_target_sidecars(target)

        recovery_point = None
        if target.is_file():
            recovery_point = backup_database(target)

        # Keep the SQLite destination inside a mode-0700 private directory.
        # A predictable sibling .restore.tmp path could be replaced with a
        # symlink between unlink and SQLite's path-based open.
        with tempfile.TemporaryDirectory(
            prefix=".stock1-restore-target-", dir=str(target.parent)
        ) as target_staging_directory:
            temporary = Path(target_staging_directory) / "restored.db"
            _online_copy(staged_backup, temporary)
            _restrict_file_permissions(temporary)
            verify_database(temporary)
            if target.is_symlink():
                raise RuntimeError("恢复目标在发布前变成符号链接，拒绝替换")
            _validate_restore_target_sidecars(target)
            temporary.replace(target)
            _fsync_directory(target.parent)

    verify_database(target)
    return recovery_point or target


def _logical_database_sha256(path: str | Path) -> str:
    """Hash a deterministic SQL dump so SQLite page-layout changes do not matter."""
    connection = sqlite3.connect(str(Path(path).expanduser().resolve()), timeout=30)
    digest = hashlib.sha256()
    try:
        for statement in connection.iterdump():
            digest.update(statement.encode("utf-8"))
            digest.update(b"\n")
    finally:
        connection.close()
    return digest.hexdigest()


def rehearse_restore(
    backup_path: str | Path,
    rehearsal_dir: str | Path,
) -> dict:
    """Restore a verified recovery point into an isolated disposable directory.

    This rehearsal never accepts or modifies an application database target.
    The temporary restored copy is integrity-checked and removed on exit.
    """
    backup_input = Path(backup_path).expanduser()
    if backup_input.is_symlink() or not backup_input.is_file():
        raise FileNotFoundError("恢复演练备份必须是存在的普通文件")
    backup = backup_input.resolve()
    manifest_result = verify_backup_manifest(backup)
    if manifest_result is None:
        raise RuntimeError("恢复演练要求备份具有 SHA-256 校验清单")
    if manifest_result.get("verified") is not True:
        raise RuntimeError(
            "恢复演练备份 SHA-256 校验失败："
            + str(manifest_result.get("reason") or "manifest_invalid")
        )
    root = Path(rehearsal_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    if not root.is_dir():
        raise NotADirectoryError("恢复演练目录必须是目录")

    import tempfile

    with tempfile.TemporaryDirectory(
        prefix="stock1-restore-rehearsal-", dir=str(root)
    ) as temporary_directory:
        staged_backup = _stage_verified_backup(
            backup, manifest_result, temporary_directory
        )
        source_verification = verify_database(staged_backup)
        rehearsal_copy = Path(temporary_directory) / "rehearsal.db"
        _online_copy(staged_backup, rehearsal_copy)
        rehearsal_verification = verify_database(rehearsal_copy)
        source_digest = _logical_database_sha256(staged_backup)
        rehearsal_digest = _logical_database_sha256(rehearsal_copy)
        if not hmac.compare_digest(source_digest, rehearsal_digest):
            raise RuntimeError("恢复演练副本与源备份逻辑内容不一致")
        return {
            "status": "passed",
            "source_logical_sha256": source_digest,
            "rehearsal_logical_sha256": rehearsal_digest,
            "source_integrity": source_verification["integrity"],
            "rehearsal_integrity": rehearsal_verification["integrity"],
            "foreign_key_violations": rehearsal_verification["foreign_key_violations"],
            "rehearsal_copy_removed": True,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="SQLite 数据库备份、校验与恢复")
    subparsers = parser.add_subparsers(dest="command", required=True)

    backup_parser = subparsers.add_parser("backup", help="创建在线一致性备份")
    backup_parser.add_argument("--database", required=True)
    backup_parser.add_argument("--backup-dir")

    verify_parser = subparsers.add_parser("verify", help="校验数据库完整性")
    verify_parser.add_argument("--database", required=True)

    rehearsal_parser = subparsers.add_parser(
        "rehearse", help="在临时隔离目录中演练备份恢复，不修改应用数据库"
    )
    rehearsal_parser.add_argument("--backup", required=True)
    rehearsal_parser.add_argument("--rehearsal-dir", required=True)

    restore_parser = subparsers.add_parser("restore", help="恢复数据库（要求应用已停止）")
    restore_parser.add_argument("--backup", required=True)
    restore_parser.add_argument("--database", required=True)
    restore_parser.add_argument("--confirm", action="store_true")
    restore_parser.add_argument(
        "--allow-legacy-unverified-backup",
        action="store_true",
        help="显式允许恢复没有 SHA-256 清单的旧版备份（不推荐）",
    )

    args = parser.parse_args()
    if (
        os.getenv("STOCK1_REQUIRE_MYSQL", "false").strip().lower() in {"1", "true", "yes", "on"}
        or os.getenv("STOCK1_DATABASE_URL", "").strip().lower().startswith("mysql")
    ):
        parser.error("此工具仅管理旧版 SQLite 文件；MySQL 备份由 scheduler 的 mysqldump 任务管理")
    if args.command == "backup":
        print(backup_database(args.database, args.backup_dir))
    elif args.command == "verify":
        print(verify_database(args.database))
    elif args.command == "rehearse":
        print(rehearse_restore(args.backup, args.rehearsal_dir))
    else:
        print(restore_database(
            args.backup,
            args.database,
            confirm=args.confirm,
            allow_legacy_unverified=args.allow_legacy_unverified_backup,
        ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
