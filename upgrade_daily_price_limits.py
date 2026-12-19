"""Create point-in-time daily price-limit snapshots."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from database_admin import backup_database, verify_database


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
        try:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS daily_price_limits (
                    code VARCHAR(10) NOT NULL,
                    trade_date DATE NOT NULL,
                    source VARCHAR(30) NOT NULL,
                    upper_limit NUMERIC(12, 4) NOT NULL,
                    lower_limit NUMERIC(12, 4) NOT NULL,
                    security_status VARCHAR(16) NOT NULL,
                    collected_at DATETIME NOT NULL,
                    PRIMARY KEY (code, trade_date, source),
                    CONSTRAINT ck_daily_price_limits_range
                        CHECK (upper_limit > 0 AND lower_limit > 0 AND upper_limit >= lower_limit),
                    CONSTRAINT ck_daily_price_limits_security_status
                        CHECK (security_status IN ('active', 'suspended', 'delisted', 'unknown'))
                )
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_daily_price_limits_date_source
                ON daily_price_limits(trade_date, source, code)
            """)
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(daily_price_limits)"
                ).fetchall()
            }
            required = {
                "code", "trade_date", "source", "upper_limit",
                "lower_limit", "security_status", "collected_at",
            }
            if not required.issubset(columns):
                raise RuntimeError("daily_price_limits 字段验证失败")
            index = connection.execute(
                "SELECT tbl_name FROM sqlite_master WHERE type='index' AND name=?",
                ("idx_daily_price_limits_date_source",),
            ).fetchone()
            if index is None or index[0] != "daily_price_limits":
                raise RuntimeError("daily_price_limits 索引验证失败")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    finally:
        connection.close()

    verify_database(database)
    return backup_path
