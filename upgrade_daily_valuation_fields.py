"""Add point-in-time daily valuation and ST fields to daily_bars."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ashare.data.legacy_sqlite_migration_guard import backup_database, verify_database

COLUMNS = {
    "pe_ttm": "REAL",
    "pb_mrq": "REAL",
    "ps_ttm": "REAL",
    "pcf_ncf_ttm": "REAL",
    "is_st": "INTEGER",
}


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
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(daily_bars)").fetchall()
        }
        if not columns:
            raise RuntimeError("daily_bars 表不存在，停止迁移")
        with connection:
            for name, sql_type in COLUMNS.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE daily_bars ADD COLUMN {name} {sql_type}"
                    )
        final_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(daily_bars)").fetchall()
        }
        missing = sorted(set(COLUMNS) - final_columns)
        if missing:
            raise RuntimeError(f"daily_bars 估值字段迁移验证失败：{missing}")
    finally:
        connection.close()
    verify_database(database)
    return backup_path
