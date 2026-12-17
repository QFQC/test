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
