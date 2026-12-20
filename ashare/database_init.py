"""Explicitly initialize the configured SQLite ORM schema.

This command creates the database file and current ORM tables. It does not
apply versioned migrations; run migrate.py apply afterwards.
"""
from __future__ import annotations

import argparse
import os


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Initialize Stock1 SQLite schema")
    parser.add_argument(
        "--database",
        help="Optional database path; relative paths are resolved from the project root.",
    )
    args = parser.parse_args(argv)
    if os.getenv("STOCK1_REQUIRE_MYSQL", "false").strip().lower() in {"1", "true", "yes", "on"}:
        parser.error("生产环境请执行 sql/v1.2.0_init_mysql.sql；不得使用 SQLite ORM 初始化器")

    # This command is an explicit initializer: importing the database module
    # must not create the configured default database as a side effect.
    os.environ["STOCK1_DATABASE_AUTO_INIT"] = "false"
    from ashare.database import engine as default_engine, init_database

    initialized_engine = init_database(args.database)
    try:
        with initialized_engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
        print("SQLite ORM schema initialized.")
    finally:
        initialized_engine.dispose()
        default_engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
