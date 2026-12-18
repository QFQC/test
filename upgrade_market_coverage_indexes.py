"""Add covering indexes for exchange-calendar market coverage queries.

The indexes match the equality/range predicates used by the market coverage
service. They are created explicitly through the versioned migration runner;
model metadata also declares them for fresh database initialization.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from database_admin import backup_database, verify_database


INDEXES = {
    "idx_daily_bars_coverage": (
        "daily_bars",
        ("trade_date", "source", "adjust_type", "code"),
    ),
    "idx_data_quality_coverage": (
        "data_quality",
        ("trade_date", "source", "adjust_type", "quality_status", "code"),
    ),
    "idx_trade_calendar_open_date": (
        "trade_calendar",
        ("is_open", "trade_date"),
    ),
}


def _index_columns(connection: sqlite3.Connection, index_name: str) -> list[str]:
    return [
        row[2]
        for row in connection.execute(
            f"PRAGMA index_info({index_name})"
        ).fetchall()
    ]


def upgrade(database: Path) -> Path:
    database = Path(database).expanduser().resolve()
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{database}")

    connection = sqlite3.connect(str(database), timeout=30)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        connection.close()

    missing_tables = sorted(
        {table for table, _ in INDEXES.values()} - tables
    )
    if missing_tables:
        raise RuntimeError(f"覆盖率索引依赖的数据表不存在：{missing_tables}")

    backup_path = backup_database(database)
    connection = sqlite3.connect(str(database), timeout=30)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        with connection:
            for index_name, (table, columns) in INDEXES.items():
                column_sql = ", ".join(columns)
                connection.execute(
                    f"CREATE INDEX IF NOT EXISTS {index_name} "
                    f"ON {table}({column_sql})"
                )

        for index_name, (_, expected_columns) in INDEXES.items():
            actual_columns = _index_columns(connection, index_name)
            if actual_columns != list(expected_columns):
                raise RuntimeError(
                    f"覆盖率索引验证失败：{index_name} {actual_columns!r}"
                )
    finally:
        connection.close()

    verify_database(database)
    return backup_path
