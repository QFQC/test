"""Add covering indexes for exchange-calendar market coverage queries.

The indexes match the equality/range predicates used by the market coverage
service. They are created explicitly through the versioned migration runner;
model metadata also declares them for fresh database initialization.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ashare.data.legacy_sqlite_migration_guard import backup_database, verify_database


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


def _index_metadata(
    connection: sqlite3.Connection,
    index_name: str,
) -> dict | None:
    """Return the actual table, columns and partial-index flag for an index."""
    row = connection.execute(
        "SELECT tbl_name FROM sqlite_master WHERE type='index' AND name=?",
        (index_name,),
    ).fetchone()
    if row is None:
        return None

    table_name = row[0]
    columns = [
        item[2]
        for item in connection.execute(
            f"PRAGMA index_info({index_name})"
        ).fetchall()
    ]
    index_rows = connection.execute(
        f"PRAGMA index_list({table_name})"
    ).fetchall()
    index_row = next(
        (item for item in index_rows if item[1] == index_name),
        None,
    )
    if index_row is None:
        raise RuntimeError(f"无法读取索引元数据：{index_name}")

    # SQLite PRAGMA index_list columns: seq, name, unique, origin, partial.
    return {
        "table": table_name,
        "columns": columns,
        "partial": bool(index_row[4]) if len(index_row) > 4 else False,
    }


def upgrade(database: Path) -> Path:
    database = Path(database).expanduser()
    if database.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    database = database.resolve()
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
        # sqlite3's legacy transaction mode does not automatically begin a
        # transaction for DDL. Start one explicitly so a conflicting index
        # name cannot leave earlier companion indexes partially installed.
        connection.execute("BEGIN IMMEDIATE")
        try:
            for index_name, (table, columns) in INDEXES.items():
                column_sql = ", ".join(columns)
                connection.execute(
                    f"CREATE INDEX IF NOT EXISTS {index_name} "
                    f"ON {table}({column_sql})"
                )

            for index_name, (expected_table, expected_columns) in INDEXES.items():
                actual = _index_metadata(connection, index_name)
                if (
                    actual is None
                    or actual["table"] != expected_table
                    or actual["columns"] != list(expected_columns)
                    or actual["partial"]
                ):
                    raise RuntimeError(
                        "覆盖率索引验证失败："
                        f"{index_name} expected_table={expected_table!r}, "
                        f"expected_columns={list(expected_columns)!r}, "
                        f"actual={actual!r}"
                    )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    finally:
        connection.close()

    verify_database(database)
    return backup_path
