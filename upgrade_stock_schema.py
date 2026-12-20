import sqlite3
from pathlib import Path
from datetime import datetime

import yaml


ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config" / "config.yaml"


def get_database_path():
    with CONFIG.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}

    relative = config.get(
        "database", {}
    ).get("path", "data/ashare.db")

    path = Path(relative)

    if not path.is_absolute():
        path = ROOT / path
    if path.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")

    return path.resolve()


def backup_database(db_path, backup_dir=None):
    """Use the hardened shared backup publisher for schema migrations."""
    from ashare.data.legacy_sqlite_migration_guard import backup_database as create_managed_backup

    return create_managed_backup(db_path, backup_dir)


def upgrade():
    db_path = get_database_path()
    if db_path.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")

    if not db_path.is_file():
        raise FileNotFoundError(
            f"数据库不存在，拒绝自动创建：{db_path}"
        )
    backup_path = backup_database(db_path)

    print("迁移前备份：", backup_path)

    connection = sqlite3.connect(
        str(db_path),
        timeout=30,
    )

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table'"
            )
        }

        if "stocks" not in tables:
            raise RuntimeError("stocks 表不存在，停止迁移")

        before_stocks = connection.execute(
            "SELECT COUNT(*) FROM stocks"
        ).fetchone()[0]

        before_bars = connection.execute(
            "SELECT COUNT(*) FROM daily_bars"
        ).fetchone()[0]

        existing_columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(stocks)"
            )
        }

        required_columns = {
            "board": "VARCHAR(30)",
            "industry_classification": "VARCHAR(50)",
            "listing_date": "DATE",
            "delisting_date": "DATE",
            "listing_status": (
                "VARCHAR(20) NOT NULL DEFAULT 'unknown'"
            ),
            "source": "VARCHAR(30)",
        }

        with connection:
            for name, definition in required_columns.items():
                if name not in existing_columns:
                    connection.execute(
                        f"ALTER TABLE stocks "
                        f"ADD COLUMN {name} {definition}"
                    )

            connection.execute("""
                CREATE TABLE IF NOT EXISTS stock_pools (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name VARCHAR(100) NOT NULL UNIQUE,
                    description TEXT,
                    pool_type VARCHAR(20) NOT NULL
                        DEFAULT 'manual',
                    created_at DATETIME NOT NULL
                        DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL
                        DEFAULT CURRENT_TIMESTAMP
                )
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS stock_pool_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pool_id INTEGER NOT NULL,
                    code VARCHAR(10) NOT NULL,
                    added_at DATETIME NOT NULL
                        DEFAULT CURRENT_TIMESTAMP,
                    notes TEXT,
                    CONSTRAINT uq_stock_pool_code
                        UNIQUE (pool_id, code),
                    CONSTRAINT fk_stock_pool_items_pool
                        FOREIGN KEY (pool_id)
                        REFERENCES stock_pools(id)
                        ON DELETE CASCADE,
                    CONSTRAINT fk_stock_pool_items_stock
                        FOREIGN KEY (code)
                        REFERENCES stocks(code)
                )
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_stock_pool_items_code
                ON stock_pool_items(code)
            """)

            after_stocks = connection.execute(
                "SELECT COUNT(*) FROM stocks"
            ).fetchone()[0]

            after_bars = connection.execute(
                "SELECT COUNT(*) FROM daily_bars"
            ).fetchone()[0]

            if (
                before_stocks != after_stocks
                or before_bars != after_bars
            ):
                raise RuntimeError(
                    "迁移前后原有记录数不一致，事务回滚"
                )

        print("股票主数据结构迁移成功")
        print("数据库：", db_path)
        print("stocks 原有记录：", before_stocks)
        print("daily_bars 原有记录：", before_bars)

        for table in ("stocks", "stock_pools", "stock_pool_items"):
            columns = connection.execute(
                f"PRAGMA table_info({table})"
            ).fetchall()
            print(
                f"{table} 字段：",
                [row[1] for row in columns],
            )

        return backup_path

    finally:
        connection.close()


if __name__ == "__main__":
    upgrade()