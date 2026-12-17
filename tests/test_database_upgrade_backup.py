import sqlite3
from pathlib import Path
from types import SimpleNamespace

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

        monkeypatch.setattr(
            upgrade_db,
            "engine",
            SimpleNamespace(url=SimpleNamespace(database=str(source_path))),
        )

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
    monkeypatch.setattr(
        upgrade_db,
        "engine",
        SimpleNamespace(url=SimpleNamespace(database=str(missing_path))),
    )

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

    monkeypatch.setattr(
        upgrade_db,
        "engine",
        SimpleNamespace(url=SimpleNamespace(database=str(source_path))),
    )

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
