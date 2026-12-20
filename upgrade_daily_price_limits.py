"""Create point-in-time daily price-limit snapshots."""
from pathlib import Path
import sqlite3
from ashare.data.legacy_sqlite_migration_guard import backup_database, verify_database

def upgrade(database: Path) -> Path:
    database = Path(database).expanduser()
    if database.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    database = database.resolve()
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{database}")
    backup = backup_database(database)
    connection = sqlite3.connect(str(database), timeout=30)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute("""CREATE TABLE IF NOT EXISTS daily_price_limits (
                code VARCHAR(10) NOT NULL, trade_date DATE NOT NULL,
                source VARCHAR(30) NOT NULL, upper_limit NUMERIC(12,4) NOT NULL,
                lower_limit NUMERIC(12,4) NOT NULL, security_status VARCHAR(16) NOT NULL,
                collected_at DATETIME NOT NULL, PRIMARY KEY(code,trade_date,source),
                CHECK(upper_limit > 0 AND lower_limit > 0 AND upper_limit >= lower_limit),
                CHECK(security_status IN ('active','suspended','delisted','unknown'))
            )""")
            connection.execute("CREATE INDEX IF NOT EXISTS idx_daily_price_limits_date_source ON daily_price_limits(trade_date,source,code)")
            cols = {row[1] for row in connection.execute("PRAGMA table_info(daily_price_limits)")}
            if not {"code","trade_date","source","upper_limit","lower_limit","security_status","collected_at"}.issubset(cols):
                raise RuntimeError("daily_price_limits 字段验证失败")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    finally:
        connection.close()
    verify_database(database)
    return backup
