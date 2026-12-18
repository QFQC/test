
"""
A股量化数据库升级程序
功能：
1. 自动备份现有 SQLite 数据库
2. 为 daily_bars 增加数据来源和质量字段
3. 创建数据源、质量、采集任务、日志和交易日历表
4. 建立行情唯一索引
5. 支持重复执行，不重复添加字段和数据表
"""

import sqlite3
from datetime import datetime
from pathlib import Path

from sqlalchemy import inspect, text



def resolve_database_path():
    """Resolve the configured SQLite file without importing the ORM initializer."""
    from ashare.config import load_config

    config = load_config()
    raw_path = (config.get("database") or {}).get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("系统配置缺少有效 database.path")
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / path
    if path.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    return path.resolve()


def get_migration_engine(db_path=None):
    """Create a SQLAlchemy engine only for an existing database; never create one."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    raw_path = Path(db_path).expanduser() if db_path is not None else None
    if raw_path is not None and raw_path.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    path = raw_path.resolve() if raw_path is not None else resolve_database_path()
    if not path.is_file():
        raise FileNotFoundError(f"数据库文件不存在，拒绝自动创建：{path}")
    return create_engine(
        URL.create("sqlite", database=str(path)),
        connect_args={"timeout": 30},
    )


def backup_database(db_path=None):
    """Create and verify a WAL-safe backup before any schema connection is opened."""

    raw_path = Path(db_path).expanduser() if db_path is not None else None
    if raw_path is not None and raw_path.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    db_path = raw_path.resolve() if raw_path is not None else resolve_database_path()

    if not db_path.is_file():
        raise FileNotFoundError(
            f"数据库文件不存在：{db_path}"
        )

    backup_dir = db_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    # Include microseconds so two upgrades in the same second never
    # overwrite an earlier recovery point.
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup_path = (
        backup_dir /
        f"ashare_before_upgrade_{timestamp}.db"
    )

    source = sqlite3.connect(str(db_path))
    destination = sqlite3.connect(str(backup_path))
    try:
        # SQLite's online backup API includes committed WAL content;
        # copying only the main .db file can silently omit recent data.
        source.backup(destination)
        integrity = destination.execute(
            "PRAGMA integrity_check"
        ).fetchone()
        if not integrity or integrity[0] != "ok":
            raise RuntimeError(
                f"数据库备份完整性检查失败：{integrity!r}"
            )
    except Exception:
        destination.close()
        source.close()
        backup_path.unlink(missing_ok=True)
        raise
    else:
        destination.close()
        source.close()

    print("数据库备份成功：")
    print(backup_path)

    return backup_path


def upgrade_daily_bars(conn):
    """为历史行情表增加字段。"""

    inspector = inspect(conn)

    if "daily_bars" not in inspector.get_table_names():
        raise RuntimeError("daily_bars 表不存在")

    existing_columns = {
        col["name"]
        for col in inspector.get_columns("daily_bars")
    }

    new_columns = {
        "source": (
            "VARCHAR(30) NOT NULL DEFAULT 'unknown'"
        ),
        "adjust_type": (
            "VARCHAR(10) NOT NULL DEFAULT 'qfq'"
        ),
        "collected_at": "DATETIME",
        "quality_status": (
            "VARCHAR(20) NOT NULL DEFAULT 'pending'"
        ),
    }

    for name, definition in new_columns.items():

        if name not in existing_columns:

            conn.execute(
                text(
                    f"ALTER TABLE daily_bars "
                    f"ADD COLUMN {name} {definition}"
                )
            )

            print(f"新增字段：daily_bars.{name}")

        else:
            print(f"字段已存在，跳过：{name}")


def create_tables(conn):
    """创建数据管理相关表。"""

    sql_list = [

        """
        CREATE TABLE IF NOT EXISTS data_sources (
            source VARCHAR(30) PRIMARY KEY,
            provider VARCHAR(100) NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            status VARCHAR(20) NOT NULL DEFAULT 'unknown',
            last_success_at DATETIME,
            cooldown_until DATETIME,
            notes TEXT,
            updated_at DATETIME
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS data_quality (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code VARCHAR(10) NOT NULL,
            trade_date DATE NOT NULL,
            source VARCHAR(30) NOT NULL,
            adjust_type VARCHAR(10) NOT NULL,
            quality_status VARCHAR(20) NOT NULL,
            checks_json TEXT,
            issues_json TEXT,
            checked_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS collect_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_type VARCHAR(30) NOT NULL,
            source VARCHAR(30) NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'pending',
            total_count INTEGER DEFAULT 0,
            success_count INTEGER DEFAULT 0,
            failed_count INTEGER DEFAULT 0,
            last_code VARCHAR(10),
            start_date DATE,
            end_date DATE,
            started_at DATETIME,
            finished_at DATETIME,
            error_message TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS collect_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER,
            level VARCHAR(20) NOT NULL,
            source VARCHAR(30),
            code VARCHAR(10),
            message TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS trade_calendar (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market VARCHAR(10) NOT NULL,
            trade_date DATE NOT NULL,
            is_open INTEGER NOT NULL,
            source VARCHAR(30),
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(market, trade_date)
        )
        """,
    ]

    for sql in sql_list:
        conn.execute(text(sql))

    print("数据管理表创建完成")


def create_indexes(conn):
    """创建索引并检查行情重复记录。"""

    duplicates = conn.execute(
        text(
            """
            SELECT code, trade_date, adjust_type, source,
                   COUNT(*) AS total
            FROM daily_bars
            GROUP BY code, trade_date, adjust_type, source
            HAVING COUNT(*) > 1
            LIMIT 5
            """
        )
    ).fetchall()

    if duplicates:
        raise RuntimeError(
            "发现重复行情，停止创建唯一索引："
            + str(duplicates)
        )

    identity_columns = ("code", "trade_date", "adjust_type", "source")
    inspector = inspect(conn)
    has_identity_constraint = any(
        tuple(item.get("column_names") or ()) == identity_columns
        for item in inspector.get_unique_constraints("daily_bars")
    )
    has_identity_index = any(
        item.get("unique")
        and tuple(item.get("column_names") or ()) == identity_columns
        for item in inspector.get_indexes("daily_bars")
    )
    if not has_identity_constraint and not has_identity_index:
        conn.execute(
            text(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS
                uq_daily_bars_identity
                ON daily_bars (
                    code,
                    trade_date,
                    adjust_type,
                    source
                )
                """
            )
        )

    conn.execute(
        text(
            """
            CREATE INDEX IF NOT EXISTS
            idx_quality_code_date
            ON data_quality(code, trade_date)
            """
        )
    )

    conn.execute(
        text(
            """
            CREATE INDEX IF NOT EXISTS
            idx_collect_tasks_status
            ON collect_tasks(status)
            """
        )
    )

    print("数据库索引创建完成")


def main():
    print("=" * 55)
    print("A股量化数据库升级")
    print("=" * 55)

    # Resolve and back up the existing file before opening a migration engine.
    db_path = resolve_database_path()
    backup_path = backup_database(db_path)
    migration_engine = get_migration_engine(db_path)

    try:
        with migration_engine.begin() as conn:
            upgrade_daily_bars(conn)
            create_tables(conn)
            create_indexes(conn)

        print("\n数据库升级成功！")
        print("备份文件：", backup_path)

    except Exception as e:
        print("\n数据库升级失败！")
        print("原因：", e)
        print("请保留备份文件，不要删除原数据库。")
        raise
    finally:
        migration_engine.dispose()


if __name__ == "__main__":
    main()
