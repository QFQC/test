"""Add a per-account monotonic execution-date watermark for paper trading."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ashare.data.legacy_sqlite_migration_guard import backup_database, verify_database


def upgrade(database: Path) -> Path:
    database = Path(database).expanduser()
    if database.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    database = database.resolve()
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{database}")

    backup_path = backup_database(database)
    connection = sqlite3.connect(str(database), timeout=30)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("BEGIN IMMEDIATE")
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "paper_accounts" not in tables:
            raise RuntimeError("paper_accounts 表不存在，拒绝执行模拟交易迁移")
        columns = {
            row[1] for row in connection.execute(
                "PRAGMA table_info(paper_accounts)"
            ).fetchall()
        }
        if "last_execution_date" not in columns:
            connection.execute(
                "ALTER TABLE paper_accounts ADD COLUMN last_execution_date DATE"
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    verify_database(database)
    return backup_path
