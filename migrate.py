"""Versioned, explicit SQLite schema migration runner.

The runner never initializes application ORM metadata and never creates a
missing database. Each legacy migration keeps its own verified pre-migration
backup; successful steps are recorded with a SHA-256 checksum.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sqlite3
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent
REGISTRY_TABLE = "schema_migrations"


@dataclass(frozen=True)
class Migration:
    version: str
    description: str
    checksum_files: tuple[str, ...]
    apply: Callable[[Path], Path | None]
    # Exact checksums recorded by deployed legacy releases before hardening-only
    # changes to backup/path handling. These are accepted only for already-
    # applied rows; new applications always record the current checksum.
    legacy_checksums: tuple[str, ...] = ()


def resolve_database_path(raw_path: str) -> Path:
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = ROOT / path
    if path.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{path}")
    return path


def _checksum(files: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    for filename in files:
        path = ROOT / filename
        if not path.is_file():
            raise FileNotFoundError(f"迁移脚本不存在：{path}")
        digest.update(filename.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _apply_stock_schema(database: Path) -> Path | None:
    import upgrade_stock_schema as migration

    original = migration.get_database_path
    migration.get_database_path = lambda: database
    try:
        return migration.upgrade()
    finally:
        migration.get_database_path = original


def _apply_base_schema(database: Path) -> Path | None:
    import upgrade_db as migration

    backup = migration.backup_database(database)
    engine = migration.get_migration_engine(database)
    try:
        with engine.begin() as connection:
            migration.upgrade_daily_bars(connection)
            migration.create_tables(connection)
            migration.create_indexes(connection)
        return backup
    finally:
        engine.dispose()


def _apply_task_items(database: Path) -> Path | None:
    import upgrade_task_items as migration
    import upgrade_db as base

    original_backup = migration.backup_database
    original_engine = migration.get_migration_engine
    migration.backup_database = lambda: base.backup_database(database)
    migration.get_migration_engine = lambda: base.get_migration_engine(database)
    try:
        return migration.upgrade()
    finally:
        migration.backup_database = original_backup
        migration.get_migration_engine = original_engine


def _apply_task_lease(database: Path) -> Path | None:
    import upgrade_task_lease as migration
    import upgrade_db as base

    original_backup = migration.backup_database
    original_engine = migration.get_migration_engine
    migration.backup_database = lambda: base.backup_database(database)
    migration.get_migration_engine = lambda: base.get_migration_engine(database)
    try:
        return migration.upgrade()
    finally:
        migration.backup_database = original_backup
        migration.get_migration_engine = original_engine


def _apply_collect_log_index(database: Path) -> Path | None:
    import upgrade_collect_log_index as migration

    return migration.upgrade(database)


def _apply_daily_bar_market_fields(database: Path) -> Path | None:
    import upgrade_daily_bar_market_fields as migration

    return migration.upgrade(database)


def _apply_daily_valuation_fields(database: Path) -> Path | None:
    import upgrade_daily_valuation_fields as migration

    return migration.upgrade(database)


def _apply_market_coverage_indexes(database: Path) -> Path | None:
    import upgrade_market_coverage_indexes as migration

    return migration.upgrade(database)


def _apply_daily_price_limits(database: Path) -> Path | None:
    import upgrade_daily_price_limits as migration
    return migration.upgrade(database)


def _apply_paper_trading(database: Path) -> Path | None:
    import upgrade_paper_trading as migration

    return migration.upgrade(database)


def _apply_paper_execution_watermark(database: Path) -> Path | None:
    import upgrade_paper_execution_watermark as migration

    return migration.upgrade(database)


def _apply_paper_order_expiry(database: Path) -> Path | None:
    import upgrade_paper_order_expiry as migration

    return migration.upgrade(database)


MIGRATIONS = (
    Migration(
        "0001_stock_master",
        "股票主数据扩展与股票池",
        ("upgrade_stock_schema.py",),
        _apply_stock_schema,
        legacy_checksums=("32f3a497838905f4b21d512d0c18104fd15d1b43a8f1292b5730de53f0e2af32",),
    ),
    Migration(
        "0002_market_data_base",
        "日线数据字段与数据采集基础表",
        ("upgrade_db.py",),
        _apply_base_schema,
        legacy_checksums=("f4a87f49363166c6c1eb49782ac0dae9024ff1f2ee284eaed3105c9024045421",),
    ),
    Migration(
        "0003_collect_task_items",
        "采集任务明细表",
        ("upgrade_task_items.py",),
        _apply_task_items,
    ),
    Migration(
        "0004_collect_task_lease",
        "采集任务租约与心跳字段",
        ("upgrade_task_lease.py",),
        _apply_task_lease,
    ),
    Migration(
        "0005_collect_log_lookup",
        "采集日志任务查询索引",
        ("upgrade_collect_log_index.py",),
        _apply_collect_log_index,
        legacy_checksums=("2c31063e7f4ffb5af46ee56b9760d7cd696323191768873e3b90bdd9ca3f6336",),
    ),
    Migration(
        "0006_daily_bar_market_fields",
        "日线交易状态、前收盘价、换手率与涨跌幅字段",
        ("upgrade_daily_bar_market_fields.py",),
        _apply_daily_bar_market_fields,
        legacy_checksums=("264519e0159bedf29717de0262811b289cc678ea0773f73cc1018117a9ecc798",),
    ),
    Migration(
        "0007_daily_valuation_fields",
        "日线估值指标与点时 ST 标记",
        ("upgrade_daily_valuation_fields.py",),
        _apply_daily_valuation_fields,
        legacy_checksums=("2f98ee0ac9bf5a933b9f0b1cde8cf622f7b21bd90d1e9fcb62890e7a91e65614",),
    ),
    Migration(
        "0008_market_coverage_indexes",
        "行情覆盖率与数据质量查询复合索引",
        ("upgrade_market_coverage_indexes.py",),
        _apply_market_coverage_indexes,
    ),
    Migration(
        "0009_paper_trading",
        "独立模拟账户、订单、成交、资金流水与持仓表",
        ("upgrade_paper_trading.py",),
        _apply_paper_trading,
    ),
    Migration(
        "0010_daily_price_limits",
        "点时历史涨跌停价格与证券状态快照",
        ("upgrade_daily_price_limits.py",),
        _apply_daily_price_limits,
    ),
    Migration(
        "0011_paper_execution_watermark",
        "模拟账户成交执行日期单调水位与并发防倒序保护",
        ("upgrade_paper_execution_watermark.py",),
        _apply_paper_execution_watermark,
    ),
    Migration(
        "0012_paper_order_expiry",
        "模拟订单显式有效日期与到期释放预留",
        ("upgrade_paper_order_expiry.py",),
        _apply_paper_order_expiry,
    ),
)


def _connect(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(database), timeout=30)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=30000")
    return connection


def _registry_exists(database: Path) -> bool:
    connection = _connect(database)
    try:
        return connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (REGISTRY_TABLE,),
        ).fetchone() is not None
    finally:
        connection.close()


def _ensure_registry(database: Path, bootstrap_backup: Path | None = None) -> None:
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{database}")
    connection = _connect(database)
    try:
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {REGISTRY_TABLE} (
                version TEXT PRIMARY KEY,
                description TEXT NOT NULL,
                checksum TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                backup_path TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migration_bootstrap (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                backup_path TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        if bootstrap_backup is not None:
            connection.execute(
                """
                INSERT OR IGNORE INTO schema_migration_bootstrap
                    (id, backup_path, created_at)
                VALUES (1, ?, ?)
                """,
                (
                    str(bootstrap_backup),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        connection.commit()
    finally:
        connection.close()


def migration_status(database: Path) -> list[dict]:
    if database.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{database}")
    connection = _connect(database)
    try:
        registry_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (REGISTRY_TABLE,),
        ).fetchone() is not None
        applied = {
            row[0]: {
                "checksum": row[1],
                "applied_at": row[2],
                "backup_path": row[3],
            }
            for row in (
                connection.execute(
                    f"SELECT version, checksum, applied_at, backup_path "
                    f"FROM {REGISTRY_TABLE}"
                ) if registry_exists else []
            )
        }
    finally:
        connection.close()

    known_versions = {migration.version for migration in MIGRATIONS}
    unknown = sorted(set(applied) - known_versions)
    if unknown:
        raise RuntimeError(f"数据库包含当前代码未知的迁移版本：{unknown}")

    results = []
    for migration in MIGRATIONS:
        current_checksum = _checksum(migration.checksum_files)
        record = applied.get(migration.version)
        if record is None:
            status = "pending"
        elif record["checksum"] == current_checksum:
            status = "applied"
        elif record["checksum"] in migration.legacy_checksums:
            status = "applied_legacy_checksum"
        else:
            status = "checksum_mismatch"
        results.append({
            "version": migration.version,
            "description": migration.description,
            "status": status,
            "applied_at": record["applied_at"] if record else None,
            "backup_path": record["backup_path"] if record else None,
        })
    return results


def _bootstrap_record_exists(database: Path) -> bool:
    if not database.is_file():
        return False
    connection = _connect(database)
    try:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migration_bootstrap'"
        ).fetchone()
        if table is None:
            return False
        row = connection.execute(
            "SELECT backup_path FROM schema_migration_bootstrap WHERE id=1"
        ).fetchone()
        return bool(row and row[0])
    finally:
        connection.close()


@contextmanager
def _migration_lock(database: Path):
    """Serialize migration runners across processes using an OS file lock."""
    lock_path = database.with_name(database.name + ".migration.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.is_symlink():
        raise RuntimeError("数据库迁移锁不能是符号链接")
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND
    flags |= getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(lock_path), flags, 0o600)
    stream = None
    acquired = False
    try:
        lock_info = os.fstat(descriptor)
        if not stat.S_ISREG(lock_info.st_mode):
            raise RuntimeError("数据库迁移锁必须是普通文件")
        path_info = os.lstat(lock_path)
        if (
            not stat.S_ISREG(path_info.st_mode)
            or path_info.st_dev != lock_info.st_dev
            or path_info.st_ino != lock_info.st_ino
        ):
            raise RuntimeError(
                "数据库迁移锁在打开期间发生变化或不是普通文件"
            )
        if lock_info.st_nlink != 1:
            raise RuntimeError(
                "数据库迁移锁必须是仅有一个硬链接的普通文件"
            )
        stream = os.fdopen(descriptor, "a+b")
        descriptor = None
        if os.name != "nt":
            os.fchmod(stream.fileno(), 0o600)
        if os.name == "nt":
            import msvcrt

            stream.seek(0, 2)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError as exc:
                raise RuntimeError(
                    f"数据库迁移正在由其他进程执行：{lock_path}"
                ) from exc
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                raise RuntimeError(
                    f"数据库迁移正在由其他进程执行：{lock_path}"
                ) from exc
        yield
    finally:
        try:
            if stream is not None and not stream.closed and acquired:
                if os.name == "nt":
                    import msvcrt

                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            if stream is not None:
                stream.close()
            elif descriptor is not None:
                os.close(descriptor)



FRESH_DATABASE_NO_BACKUP = "fresh-database://no-prior-data"


def register_fresh_database(database: Path) -> list[str]:
    """Register a brand-new ORM-created database without fabricating a backup.

    This is only valid for a schema freshly created from the current ORM
    metadata. Existing databases must use the regular migration workflow.
    The bootstrap marker explicitly records that no prior data existed to
    recover; it is not represented as a backup file.
    """
    database = Path(database)
    if database.is_symlink() or not database.is_file():
        raise RuntimeError("全新数据库登记要求已创建的普通数据库文件")

    from ashare.database import Base

    connection = _connect(database)
    try:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        }
        expected_tables = set(Base.metadata.tables)
        missing_tables = sorted(expected_tables - tables)
        if missing_tables:
            raise RuntimeError(f"全新数据库缺少 ORM 表：{missing_tables}")

        missing_columns = []
        for table_name, table in Base.metadata.tables.items():
            actual_columns = {
                row[1] for row in connection.execute(
                    f"PRAGMA table_info('{table_name}')"
                )
            }
            for column in table.columns:
                if column.name not in actual_columns:
                    missing_columns.append(f"{table_name}.{column.name}")
        if missing_columns:
            raise RuntimeError(f"全新数据库缺少 ORM 字段：{missing_columns}")

        actual_indexes = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        expected_indexes = {
            index.name
            for table in Base.metadata.tables.values()
            for index in table.indexes
        }
        missing_indexes = sorted(expected_indexes - actual_indexes)
        if missing_indexes:
            raise RuntimeError(f"全新数据库缺少 ORM 索引：{missing_indexes}")

        if REGISTRY_TABLE in tables or "schema_migration_bootstrap" in tables:
            raise RuntimeError("数据库已存在迁移登记，拒绝覆盖")

        now = datetime.now(timezone.utc).isoformat()
        connection.execute(
            f"""
            CREATE TABLE {REGISTRY_TABLE} (
                version TEXT PRIMARY KEY,
                description TEXT NOT NULL,
                checksum TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                backup_path TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE schema_migration_bootstrap (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                backup_path TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO schema_migration_bootstrap(id, backup_path, created_at)
            VALUES (1, ?, ?)
            """,
            (FRESH_DATABASE_NO_BACKUP, now),
        )
        for migration in MIGRATIONS:
            connection.execute(
                f"""
                INSERT INTO {REGISTRY_TABLE}
                    (version, description, checksum, applied_at, backup_path)
                VALUES (?, ?, ?, ?, NULL)
                """,
                (
                    migration.version,
                    migration.description,
                    _checksum(migration.checksum_files),
                    now,
                ),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    states = migration_status(database)
    invalid = [row for row in states if row["status"] != "applied"]
    if invalid:
        raise RuntimeError(f"全新数据库迁移登记校验失败：{invalid}")
    return [migration.version for migration in MIGRATIONS]

def apply_migrations(database: Path) -> list[str]:
    if database.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{database}")
    with _migration_lock(database):
        return _apply_migrations_locked(database)


def _apply_migrations_locked(database: Path) -> list[str]:
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{database}")
    bootstrap_backup = None
    if not _registry_exists(database) or not _bootstrap_record_exists(database):
        # Preserve the exact pre-bootstrap state, including databases that
        # already have a legacy registry but predate bootstrap recovery tracking.
        from database_admin import backup_database

        bootstrap_backup = backup_database(database)

    _ensure_registry(database, bootstrap_backup=bootstrap_backup)
    results = migration_status(database)
    mismatches = [row["version"] for row in results if row["status"] == "checksum_mismatch"]
    if mismatches:
        raise RuntimeError(
            f"已应用迁移的脚本校验和发生变化，拒绝继续：{mismatches}"
        )

    applied_now = []
    for migration, state in zip(MIGRATIONS, results):
        if state["status"] in ("applied", "applied_legacy_checksum"):
            continue

        # Every migration is deliberately invoked only after the user passes
        # --apply. Legacy scripts create and verify their own recovery point.
        backup_path = migration.apply(database)
        checksum = _checksum(migration.checksum_files)
        connection = _connect(database)
        try:
            connection.execute(
                f"""
                INSERT INTO {REGISTRY_TABLE}
                    (version, description, checksum, applied_at, backup_path)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    migration.version,
                    migration.description,
                    checksum,
                    datetime.now(timezone.utc).isoformat(),
                    str(backup_path) if backup_path else None,
                ),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        applied_now.append(migration.version)
    return applied_now


def main() -> int:
    parser = argparse.ArgumentParser(description="SQLite 版本化数据库迁移管理")
    parser.add_argument("--database", required=True, help="必须显式指定现有 SQLite 数据库")
    parser.add_argument("command", choices=("status", "plan", "apply"))
    args = parser.parse_args()

    database = resolve_database_path(args.database)
    # Status and plan must observe a stable schema snapshot. Apply keeps the
    # same lock through its final status report so no second runner can start
    # between migration completion and the operator-facing result.
    with _migration_lock(database):
        if args.command == "apply":
            completed = _apply_migrations_locked(database)
            print("本次执行迁移：", completed or "无，数据库已是最新版本")
        states = migration_status(database)

        if args.command == "status":
            for row in states:
                print(f"{row['version']}  {row['status']:<17}  {row['description']}")
            return 0

        if args.command == "plan":
            pending = [row for row in states if row["status"] == "pending"]
            print(f"数据库：{database}")
            print(f"待执行迁移：{len(pending)}")
            for row in pending:
                print(f"  {row['version']}  {row['description']}")
            if any(row["status"] == "checksum_mismatch" for row in states):
                raise RuntimeError("迁移校验和不一致，请先人工审查")
            return 0

        for row in states:
            print(f"{row['version']}  {row['status']:<17}  {row['description']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
