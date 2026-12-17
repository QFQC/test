import sqlite3
from pathlib import Path

import pytest

import upgrade_db


def test_backup_database_uses_sqlite_online_backup_with_wal(tmp_path, monkeypatch):
    source_path = tmp_path / "source.db"
    source = sqlite3.connect(source_path)
    try:
        source.execute("PRAGMA journal_mode=WAL")
        source.execute("CREATE TABLE sample (value INTEGER NOT NULL)")
        source.execute("INSERT INTO sample(value) VALUES (42)")
        source.commit()

        monkeypatch.setattr(upgrade_db, "resolve_database_path", lambda: source_path)

        backup_path = upgrade_db.backup_database()
        assert Path(backup_path).is_file()

        backup = sqlite3.connect(backup_path)
        try:
            assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert backup.execute("SELECT value FROM sample").fetchone()[0] == 42
        finally:
            backup.close()
    finally:
        source.close()


def test_backup_database_rejects_missing_source(tmp_path, monkeypatch):
    missing_path = tmp_path / "missing.db"
    monkeypatch.setattr(upgrade_db, "resolve_database_path", lambda: missing_path)

    with pytest.raises(FileNotFoundError):
        upgrade_db.backup_database()


def test_backup_database_creates_distinct_recovery_points(tmp_path, monkeypatch):
    source_path = tmp_path / "source.db"
    source = sqlite3.connect(source_path)
    try:
        source.execute("CREATE TABLE sample (value INTEGER)")
        source.commit()
    finally:
        source.close()

    monkeypatch.setattr(upgrade_db, "resolve_database_path", lambda: source_path)

    first = upgrade_db.backup_database()
    second = upgrade_db.backup_database()

    assert first != second
    assert Path(first).is_file()
    assert Path(second).is_file()


def test_collect_log_index_migration_uses_configured_database_path(tmp_path, monkeypatch):
    import yaml
    import upgrade_collect_log_index as migration

    config_path = tmp_path / "config.yaml"
    db_path = tmp_path / "custom" / "market.db"
    db_path.parent.mkdir()
    db = sqlite3.connect(db_path)
    try:
        db.execute("CREATE TABLE collect_logs (id INTEGER PRIMARY KEY, task_id INTEGER)")
        db.commit()
    finally:
        db.close()

    config_path.write_text(
        yaml.safe_dump({"database": {"path": str(db_path)}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(migration, "CONFIG", config_path)

    assert migration.resolve_database_path() == db_path.resolve()
    backup_path = migration.upgrade(db_path)
    assert Path(backup_path).is_file()

    check = sqlite3.connect(db_path)
    try:
        columns = [
            row[2]
            for row in check.execute(
                "PRAGMA index_info(idx_collect_logs_task_id_id)"
            ).fetchall()
        ]
        assert columns == ["task_id", "id"]
    finally:
        check.close()


def test_collect_log_index_migration_refuses_missing_database(tmp_path):
    import upgrade_collect_log_index as migration

    with pytest.raises(FileNotFoundError):
        migration.upgrade(tmp_path / "missing.db")


def test_task_item_migration_validates_relative_counts_not_fixed_dataset_sizes():
    import upgrade_task_items

    before = {"collect_tasks": 37, "daily_bars": 125_000}
    after = {"collect_tasks": 37, "daily_bars": 125_000}
    upgrade_task_items.validate_preserved_counts(before, after)

    with pytest.raises(RuntimeError, match="数量不一致"):
        upgrade_task_items.validate_preserved_counts(
            before,
            {"collect_tasks": 37, "daily_bars": 124_999},
        )


def test_stock_schema_migration_backup_is_integrity_checked(tmp_path):
    import upgrade_stock_schema

    source_path = tmp_path / "stocks.db"
    source = sqlite3.connect(source_path)
    try:
        source.execute("PRAGMA journal_mode=WAL")
        source.execute("CREATE TABLE stocks (code TEXT PRIMARY KEY)")
        source.execute("INSERT INTO stocks(code) VALUES ('sh600000')")
        source.commit()

        backup_path = upgrade_stock_schema.backup_database(
            source_path,
            tmp_path / "schema_backups",
        )
    finally:
        source.close()

    backup = sqlite3.connect(backup_path)
    try:
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert backup.execute("SELECT code FROM stocks").fetchone()[0] == "sh600000"
    finally:
        backup.close()


def test_migration_engine_requires_an_existing_database(tmp_path):
    with pytest.raises(FileNotFoundError, match="拒绝自动创建"):
        upgrade_db.get_migration_engine(tmp_path / "missing.db")


def test_migration_engine_does_not_run_application_schema_initialization(tmp_path):
    from sqlalchemy import inspect

    db_path = tmp_path / "bare.db"
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("CREATE TABLE only_existing (id INTEGER PRIMARY KEY)")
        connection.commit()
    finally:
        connection.close()

    engine = upgrade_db.get_migration_engine(db_path)
    try:
        with engine.connect() as connection:
            assert inspect(connection).get_table_names() == ["only_existing"]
    finally:
        engine.dispose()


def test_migration_scripts_do_not_import_database_initializer():
    for filename in ("upgrade_db.py", "upgrade_task_items.py", "upgrade_task_lease.py"):
        source = (Path(__file__).resolve().parents[1] / filename).read_text(encoding="utf-8")
        assert "ashare.database" not in source


def test_task_item_migration_backs_up_before_creating_table(tmp_path, monkeypatch):
    import upgrade_task_items

    db_path = tmp_path / "items.db"
    connection = sqlite3.connect(db_path)
    try:
        connection.executescript("""
            CREATE TABLE collect_tasks (id INTEGER PRIMARY KEY);
            CREATE TABLE daily_bars (id INTEGER PRIMARY KEY);
            INSERT INTO collect_tasks(id) VALUES (7);
            INSERT INTO daily_bars(id) VALUES (11);
        """)
        connection.commit()
    finally:
        connection.close()

    monkeypatch.setattr(upgrade_db, "resolve_database_path", lambda: db_path)
    backup_path = upgrade_task_items.upgrade()

    backup = sqlite3.connect(backup_path)
    try:
        tables = {
            row[0] for row in backup.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "collect_task_items" not in tables
        assert backup.execute("SELECT COUNT(*) FROM collect_tasks").fetchone()[0] == 1
        assert backup.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0] == 1
    finally:
        backup.close()

    migrated = sqlite3.connect(db_path)
    try:
        assert migrated.execute(
            "SELECT COUNT(*) FROM collect_task_items"
        ).fetchone()[0] == 0
    finally:
        migrated.close()


def test_task_lease_migration_backs_up_before_adding_lease_columns(tmp_path, monkeypatch):
    import upgrade_task_lease

    db_path = tmp_path / "lease.db"
    connection = sqlite3.connect(db_path)
    try:
        connection.executescript("""
            CREATE TABLE collect_tasks (id INTEGER PRIMARY KEY, status TEXT);
            CREATE TABLE daily_bars (id INTEGER PRIMARY KEY);
            CREATE TABLE collect_task_items (id INTEGER PRIMARY KEY);
            INSERT INTO collect_tasks(id, status) VALUES (3, 'completed');
            INSERT INTO daily_bars(id) VALUES (9);
            INSERT INTO collect_task_items(id) VALUES (5);
        """)
        connection.commit()
    finally:
        connection.close()

    monkeypatch.setattr(upgrade_db, "resolve_database_path", lambda: db_path)
    backup_path = upgrade_task_lease.upgrade()

    backup = sqlite3.connect(backup_path)
    try:
        columns = {
            row[1] for row in backup.execute("PRAGMA table_info(collect_tasks)")
        }
        assert not {"worker_id", "heartbeat_at", "lease_version"} & columns
        assert backup.execute("SELECT COUNT(*) FROM collect_tasks").fetchone()[0] == 1
    finally:
        backup.close()

    migrated = sqlite3.connect(db_path)
    try:
        columns = {
            row[1] for row in migrated.execute("PRAGMA table_info(collect_tasks)")
        }
        assert {"worker_id", "heartbeat_at", "lease_version"} <= columns
    finally:
        migrated.close()
