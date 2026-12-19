"""Initialize a brand-new Stock1 SQLite database.

The initializer creates the current ORM schema and atomically registers all
versioned migrations. It refuses to initialize a database containing existing
application tables. No backup is created because this path is for a database
with no prior application data.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Initialize a fresh Stock1 SQLite database")
    parser.add_argument(
        "--database",
        help="Optional database path; relative paths are resolved from the project root.",
    )
    args = parser.parse_args(argv)

    # Prevent importing ashare.database from implicitly creating the default DB.
    os.environ["STOCK1_DATABASE_AUTO_INIT"] = "false"
    from ashare.database import (
        PROJECT_ROOT,
        Base,
        engine as default_engine,
        get_config_value,
        init_database,
    )
    from migrate import register_fresh_database

    raw_path = args.database or get_config_value(
        "database", "path", default="data/ashare.db"
    )
    database = Path(raw_path).expanduser()
    if not database.is_absolute():
        database = PROJECT_ROOT / database
    if database.is_symlink():
        raise RuntimeError("数据库初始化目标不能是符号链接")
    database = database.resolve()
    database.parent.mkdir(parents=True, exist_ok=True)

    # Never layer the current ORM schema over an existing production database.
    if database.exists() and database.stat().st_size:
        probe = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        try:
            existing_tables = {
                row[0] for row in probe.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
            }
        finally:
            probe.close()
        if existing_tables:
            raise RuntimeError(
                "目标数据库已包含应用表，拒绝按全新数据库初始化："
                + ", ".join(sorted(existing_tables)[:10])
            )

    initialized_engine = init_database(database)
    try:
        with initialized_engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
        registered = register_fresh_database(database)
        print("SQLite ORM schema initialized.")
        print("Registered migrations:", ", ".join(registered))
        print("Bootstrap recovery mode: fresh database; no backup created.")
    finally:
        initialized_engine.dispose()
        default_engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
