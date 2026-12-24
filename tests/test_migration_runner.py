import ast
import os
import sqlite3
from pathlib import Path

import pytest

import migrate


def create_minimal_legacy_db(path):
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE stocks (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                market TEXT NOT NULL,
                industry TEXT NOT NULL,
                updated_at DATETIME
            );
            CREATE TABLE daily_bars (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                trade_date DATE NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,
                amount REAL NOT NULL
            );
            CREATE TABLE collect_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_type TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            );
            CREATE TABLE collect_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER,
                level TEXT NOT NULL,
                message TEXT NOT NULL
            );
            INSERT INTO stocks(code, name, market, industry)
                VALUES ('sh600000', '浦发银行', 'SH', '银行');
            INSERT INTO daily_bars(
                code, trade_date, open, high, low, close, volume, amount
            ) VALUES ('sh600000', '2024-01-02', 10, 11, 9, 10, 100, 1000);
            INSERT INTO collect_tasks(task_type, source, status)
                VALUES ('daily', 'baostock', 'completed');
            """
        )
        connection.commit()
    finally:
        connection.close()


def test_database_path_requires_existing_file(tmp_path):
    with pytest.raises(FileNotFoundError, match="拒绝自动创建"):
        migrate.resolve_database_path(str(tmp_path / "missing.db"))


def test_registry_records_applied_migration_and_detects_checksum_drift(tmp_path, monkeypatch):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    monkeypatch.setattr(
        migrate,
        "MIGRATIONS",
        (
            migrate.Migration(
                "test_0001",
                "test migration",
                ("migrate.py",),
                lambda _: None,
            ),
        ),
    )

    assert migrate.migration_status(database)[0]["status"] == "pending"
    migrate._ensure_registry(database)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            """
            INSERT INTO schema_migrations
                (version, description, checksum, applied_at, backup_path)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("test_0001", "test migration", "wrong", "2026-01-01T00:00:00+00:00", None),
        )
        connection.commit()
    finally:
        connection.close()

    assert migrate.migration_status(database)[0]["status"] == "checksum_mismatch"
    with pytest.raises(RuntimeError, match="校验和"):
        migrate.apply_migrations(database)


def test_verified_legacy_checksum_is_accepted_without_reapplying(tmp_path, monkeypatch):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    calls = {"apply": 0}

    def should_not_apply(_):
        calls["apply"] += 1
        raise AssertionError("already-applied legacy migration must not rerun")

    monkeypatch.setattr(
        migrate,
        "MIGRATIONS",
        (
            migrate.Migration(
                "legacy_0001",
                "verified legacy migration",
                ("migrate.py",),
                should_not_apply,
                legacy_checksums=("verified-legacy-checksum",),
            ),
        ),
    )
    migrate._ensure_registry(database)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "INSERT INTO schema_migration_bootstrap(id, backup_path, created_at) "
            "VALUES (1, ?, ?)",
            ("existing-backup.db", "2026-01-01T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO schema_migrations "
            "(version, description, checksum, applied_at, backup_path) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "legacy_0001",
                "verified legacy migration",
                "verified-legacy-checksum",
                "2026-01-01T00:00:00+00:00",
                "existing-backup.db",
            ),
        )
        connection.commit()
    finally:
        connection.close()

    assert migrate.migration_status(database)[0]["status"] == "applied_legacy_checksum"
    assert migrate._apply_migrations_locked(database) == []
    assert calls["apply"] == 0


def test_registry_rejects_unknown_migration_versions(tmp_path):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            """
            CREATE TABLE schema_migrations (
                version TEXT PRIMARY KEY,
                description TEXT NOT NULL,
                checksum TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                backup_path TEXT
            )
            """
        )
        connection.execute(
            "INSERT INTO schema_migrations VALUES (?, ?, ?, ?, ?)",
            ("9999_unknown", "unknown", "abc", "2026-01-01", None),
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(RuntimeError, match="未知"):
        migrate.migration_status(database)


def test_migration_status_does_not_create_missing_database(tmp_path):
    database = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        migrate.migration_status(database)
    assert not database.exists()


def test_legacy_migration_pipeline_is_idempotent_and_preserves_rows(tmp_path, monkeypatch):
    database = tmp_path / "legacy.db"
    create_minimal_legacy_db(database)
    monkeypatch.setattr(migrate, "ROOT", __import__("pathlib").Path(__file__).resolve().parents[1])

    completed = migrate.apply_migrations(database)
    assert completed == [item.version for item in migrate.MIGRATIONS]
    assert migrate.apply_migrations(database) == []
    # The initial migration-registry DDL also gets a pre-change recovery point.
    bootstrap_backups = list((tmp_path / "backups").glob("*.db"))
    assert bootstrap_backups
    pre_registry_backup = None
    for candidate in bootstrap_backups:
        bootstrap_connection = sqlite3.connect(candidate)
        try:
            has_registry = bootstrap_connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
        finally:
            bootstrap_connection.close()
        if has_registry is None:
            pre_registry_backup = candidate
            break
    assert pre_registry_backup is not None

    connection = sqlite3.connect(database)
    try:
        assert connection.execute("SELECT COUNT(*) FROM stocks").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM collect_tasks").fetchone()[0] == 1
        task_columns = {
            row[1] for row in connection.execute(
                "PRAGMA table_info(collect_tasks)"
            ).fetchall()
        }
        assert "adjust_type" in task_columns
        assert connection.execute(
            "SELECT adjust_type FROM collect_tasks LIMIT 1"
        ).fetchone()[0] == "qfq"
        assert connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == len(migrate.MIGRATIONS)
        bootstrap_record = connection.execute(
            "SELECT backup_path FROM schema_migration_bootstrap WHERE id=1"
        ).fetchone()
        assert bootstrap_record is not None
        assert bootstrap_record[0] == str(pre_registry_backup)
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        # The versioned runner must apply migration 0008, not merely expose
        # the standalone migration script.
        assert migrate.migration_status(database)[-1]["version"] == "0013_collect_task_adjust_type"
        assert migrate.migration_status(database)[-1]["status"] == "applied"
        account_columns = {
            row[1] for row in connection.execute(
                "PRAGMA table_info(paper_accounts)"
            ).fetchall()
        }
        assert "last_execution_date" in account_columns
        order_columns = {
            row[1] for row in connection.execute(
                "PRAGMA table_info(paper_orders)"
            ).fetchall()
        }
        assert "expires_on" in order_columns
        expected_indexes = {
            "idx_paper_orders_status_expiry": (
                "paper_orders", ["status", "expires_on"]
            ),
            "idx_daily_bars_coverage": (
                "daily_bars", ["trade_date", "source", "adjust_type", "code"]
            ),
            "idx_data_quality_coverage": (
                "data_quality",
                ["trade_date", "source", "adjust_type", "quality_status", "code"],
            ),
            "idx_trade_calendar_open_date": (
                "trade_calendar", ["is_open", "trade_date"]
            ),
        }
        for index_name, (table_name, expected_columns) in expected_indexes.items():
            index_table = connection.execute(
                "SELECT tbl_name FROM sqlite_master "
                "WHERE type='index' AND name=?",
                (index_name,),
            ).fetchone()
            assert index_table == (table_name,)
            actual_columns = [
                row[2]
                for row in connection.execute(
                    f"PRAGMA index_info({index_name})"
                ).fetchall()
            ]
            assert actual_columns == expected_columns
    finally:
        connection.close()


def test_migration_lock_rejects_concurrent_runner(tmp_path):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()

    with migrate._migration_lock(database):
        with pytest.raises(RuntimeError, match="正在由其他进程执行"):
            with migrate._migration_lock(database):
                pass


def test_migration_lock_releases_after_exception(tmp_path):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()

    with pytest.raises(RuntimeError, match="sentinel"):
        with migrate._migration_lock(database):
            raise RuntimeError("sentinel")

    with migrate._migration_lock(database):
        pass


def test_migration_lock_rejects_symlink_without_touching_target(tmp_path):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    target = tmp_path / "outside.lock"
    target.write_bytes(b"preserve")
    lock_path = database.with_name(database.name + ".migration.lock")
    lock_path.symlink_to(target)

    with pytest.raises(RuntimeError, match="符号链接"):
        with migrate._migration_lock(database):
            pass

    assert target.read_bytes() == b"preserve"
    assert lock_path.is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="POSIX hard-link semantics")
def test_migration_lock_rejects_hardlinked_file(tmp_path):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    target = tmp_path / "outside.lock"
    target.write_bytes(b"preserve")
    lock_path = database.with_name(database.name + ".migration.lock")
    os.link(target, lock_path)

    with pytest.raises(RuntimeError, match="硬链接"):
        with migrate._migration_lock(database):
            pass

    assert target.read_bytes() == b"preserve"


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO semantics")
def test_migration_lock_rejects_fifo(tmp_path):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    lock_path = database.with_name(database.name + ".migration.lock")
    os.mkfifo(lock_path)

    with pytest.raises(RuntimeError, match="普通文件"):
        with migrate._migration_lock(database):
            pass

    assert lock_path.exists()


def test_migration_cli_path_rejects_database_symlink(tmp_path):
    target = tmp_path / "real.db"
    sqlite3.connect(target).close()
    link = tmp_path / "linked.db"
    link.symlink_to(target)

    with pytest.raises(RuntimeError, match="不能是符号链接"):
        migrate.resolve_database_path(str(link))
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        migrate.migration_status(link)
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        migrate.apply_migrations(link)

    assert target.exists()
    assert not (tmp_path / "real.db.migration.lock").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor/path race semantics")
def test_migration_lock_detects_path_replacement_after_open(monkeypatch, tmp_path):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    lock_path = database.with_name(database.name + ".migration.lock")
    target = tmp_path / "outside.lock"
    target.write_bytes(b"preserve")
    real_open = os.open
    swapped = False

    monkeypatch.delattr(migrate.os, "O_NOFOLLOW", raising=False)

    def open_then_swap(path, flags, mode=0o777, *, dir_fd=None):
        nonlocal swapped
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        if Path(path) == lock_path and not swapped:
            lock_path.unlink()
            lock_path.symlink_to(target)
            swapped = True
        return descriptor

    monkeypatch.setattr(migrate.os, "open", open_then_swap)
    with pytest.raises(RuntimeError, match="打开期间发生变化"):
        with migrate._migration_lock(database):
            pass

    assert swapped is True
    assert target.read_bytes() == b"preserve"
    assert lock_path.is_symlink()


def test_migration_runner_recovers_if_process_stops_before_registry_record(
    tmp_path, monkeypatch
):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    monkeypatch.setattr(
        migrate,
        "ROOT",
        Path(__file__).resolve().parents[1],
    )

    calls = {"apply": 0}

    def idempotent_migration(path):
        calls["apply"] += 1
        connection = sqlite3.connect(path)
        try:
            with connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS crash_recovery_probe "
                    "(value INTEGER PRIMARY KEY)"
                )
                connection.execute(
                    "INSERT OR IGNORE INTO crash_recovery_probe(value) VALUES (1)"
                )
        finally:
            connection.close()
        return None

    monkeypatch.setattr(
        migrate,
        "MIGRATIONS",
        (
            migrate.Migration(
                "test_crash_recovery",
                "simulated interrupted migration",
                ("migrate.py",),
                idempotent_migration,
            ),
        ),
    )

    original_connect = migrate._connect
    connect_calls = {"count": 0}

    def fail_before_registry_record(path):
        connect_calls["count"] += 1
        if connect_calls["count"] == 4:
            raise RuntimeError("simulated stop before migration registry commit")
        return original_connect(path)

    monkeypatch.setattr(migrate, "_connect", fail_before_registry_record)
    with pytest.raises(RuntimeError, match="simulated stop"):
        migrate.apply_migrations(database)

    # The schema change committed, but the migration registry did not.
    connection = sqlite3.connect(database)
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM crash_recovery_probe"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM schema_migrations"
        ).fetchone()[0] == 0
    finally:
        connection.close()

    monkeypatch.setattr(migrate, "_connect", original_connect)
    assert migrate.apply_migrations(database) == ["test_crash_recovery"]
    assert calls["apply"] == 2

    connection = sqlite3.connect(database)
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM crash_recovery_probe"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT version FROM schema_migrations"
        ).fetchall() == [("test_crash_recovery",)]
    finally:
        connection.close()


def test_standalone_migration_helpers_reject_database_symlinks(tmp_path):
    import upgrade_db
    import upgrade_daily_bar_market_fields
    import upgrade_daily_valuation_fields
    import upgrade_market_coverage_indexes

    target = tmp_path / "real.db"
    connection = sqlite3.connect(target)
    try:
        connection.execute(
            "CREATE TABLE daily_bars (id INTEGER PRIMARY KEY)"
        )
        connection.execute(
            "CREATE TABLE data_quality (id INTEGER PRIMARY KEY)"
        )
        connection.execute(
            "CREATE TABLE trade_calendar (id INTEGER PRIMARY KEY)"
        )
        connection.commit()
    finally:
        connection.close()

    linked = tmp_path / "linked.db"
    linked.symlink_to(target)

    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_db.get_migration_engine(linked)
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_db.backup_database(linked)
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_daily_bar_market_fields.upgrade(linked)
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_daily_valuation_fields.upgrade(linked)
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_market_coverage_indexes.upgrade(linked)

    assert target.is_file()
    assert not (tmp_path / "backups").exists()


def test_stock_schema_helpers_reject_database_symlinks(tmp_path, monkeypatch):
    import yaml
    import upgrade_stock_schema

    target = tmp_path / "real.db"
    sqlite3.connect(target).close()
    linked = tmp_path / "linked.db"
    linked.symlink_to(target)
    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump({"database": {"path": str(linked)}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(upgrade_stock_schema, "CONFIG", config)

    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_stock_schema.get_database_path()
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_stock_schema.backup_database(linked)

    assert target.is_file()
    assert not (tmp_path / "backups").exists()


def test_collect_log_migration_uses_shared_backup_publisher_and_rejects_symlink(
    tmp_path, monkeypatch
):
    from ashare.data import legacy_sqlite_migration_guard
    import upgrade_collect_log_index

    target = tmp_path / "market.db"
    sqlite3.connect(target).close()
    expected_backup = tmp_path / "managed-backup.db"
    calls = []

    def managed_backup(source, backup_dir=None):
        calls.append((Path(source), backup_dir))
        return expected_backup

    monkeypatch.setattr(legacy_sqlite_migration_guard, "backup_database", managed_backup)
    assert upgrade_collect_log_index.backup_database(target) == expected_backup
    assert calls == [(target, None)]

    linked = tmp_path / "linked.db"
    linked.symlink_to(target)
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_collect_log_index.resolve_database_path(linked)
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        upgrade_collect_log_index.upgrade(linked)

    assert target.is_file()


def test_market_coverage_index_migration_is_registered_after_valuation():
    versions = [migration.version for migration in migrate.MIGRATIONS]
    assert versions.index("0008_market_coverage_indexes") > versions.index(
        "0007_daily_valuation_fields"
    )


def test_explicit_database_initializer_disables_implicit_default_database_creation():
    source = (Path(__file__).resolve().parents[1] / "ashare" / "database_init.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    top_level_database_imports = [
        node for node in module.body
        if isinstance(node, ast.ImportFrom) and node.module == "ashare.database"
    ]
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    auto_init_assignment = next(
        index for index, node in enumerate(main.body)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Subscript) for target in node.targets)
        and isinstance(node.value, ast.Constant)
        and node.value.value == "false"
    )
    database_import = next(
        index for index, node in enumerate(main.body)
        if isinstance(node, ast.ImportFrom) and node.module == "ashare.database"
    )

    assert top_level_database_imports == []
    assert auto_init_assignment < database_import


def test_daily_valuation_migration_accepts_verified_deployed_checksum(tmp_path, monkeypatch):
    database = tmp_path / "market.db"
    sqlite3.connect(database).close()
    migration = next(
        item for item in migrate.MIGRATIONS
        if item.version == "0007_daily_valuation_fields"
    )
    calls = {"apply": 0}

    def should_not_apply(_):
        calls["apply"] += 1
        raise AssertionError("deployed migration must not be applied again")

    monkeypatch.setattr(
        migrate,
        "MIGRATIONS",
        (migrate.Migration(
            migration.version,
            migration.description,
            migration.checksum_files,
            should_not_apply,
            legacy_checksums=migration.legacy_checksums,
        ),),
    )
    migrate._ensure_registry(database)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "INSERT INTO schema_migration_bootstrap(id, backup_path, created_at) "
            "VALUES (1, ?, ?)",
            ("existing-backup.db", "2026-12-18T02:36:46.817639+00:00"),
        )
        connection.execute(
            "INSERT INTO schema_migrations "
            "(version, description, checksum, applied_at, backup_path) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "0007_daily_valuation_fields",
                migration.description,
                "2f98ee0ac9bf5a933b9f0b1cde8cf622f7b21bd90d1e9fcb62890e7a91e65614",
                "2026-12-18T02:36:46.817639+00:00",
                "existing-backup.db",
            ),
        )
        connection.commit()
    finally:
        connection.close()

    assert migrate.migration_status(database)[0]["status"] == "applied_legacy_checksum"
    assert migrate._apply_migrations_locked(database) == []
    assert calls["apply"] == 0
