"""Private SQLite safety helpers used only by legacy local schema migrations.

Production services use MySQL and versioned MySQL SQL migrations. This module is
not an application backup service, has no scheduler/API/CLI entry point, and is
never used by the production MySQL runtime.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path


def verify_database(database: str | Path) -> dict:
    path = Path(database).expanduser()
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("SQLite migration database must be an existing regular file")
    connection = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"SQLite migration database integrity check failed: {integrity}")
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError("SQLite migration database has foreign-key violations")
        return {"integrity": integrity, "foreign_key_violations": 0}
    finally:
        connection.close()


def backup_database(database: str | Path, backup_dir: str | Path | None = None) -> Path:
    """Pin a one-off pre-migration snapshot for legacy SQLite-only tooling."""
    source_path = Path(database).expanduser()
    if source_path.is_symlink():
        raise RuntimeError("SQLite migration source 不能是符号链接")
    if not source_path.is_file():
        raise FileNotFoundError(f"SQLite migration source does not exist: {source_path}")
    source_path = source_path.resolve()
    verify_database(source_path)
    destination_dir = (
        Path(backup_dir).expanduser() if backup_dir is not None
        else source_path.parent / "backups"
    )
    if destination_dir.is_symlink():
        raise RuntimeError("SQLite migration snapshot directory cannot be a symlink")
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination_dir = destination_dir.resolve()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    destination = destination_dir / f"{source_path.stem}_migration_{stamp}.db"
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    with tempfile.NamedTemporaryFile(
        prefix=".migration-", suffix=".db", dir=destination_dir, delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        source = sqlite3.connect(f"file:{source_path.as_posix()}?mode=ro", uri=True)
        target = sqlite3.connect(temporary_path)
        try:
            source.backup(target)
            target.commit()
        finally:
            target.close()
            source.close()
        verify_database(temporary_path)
        if os.name != "nt":
            os.chmod(temporary_path, 0o600)
        os.link(temporary_path, destination)
        temporary_path.unlink()
        return destination
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass
