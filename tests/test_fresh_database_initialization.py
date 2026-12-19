from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import migrate
from ashare.database import Base, assert_schema_migrated, create_database_engine


def test_fresh_database_registration_records_all_migrations_without_backup(tmp_path):
    database = tmp_path / "fresh.db"
    engine = create_database_engine(database, create_parent=True)
    try:
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()

    registered = migrate.register_fresh_database(database)

    assert registered == [item.version for item in migrate.MIGRATIONS]
    assert all(item["status"] == "applied" for item in migrate.migration_status(database))
    engine = create_database_engine(database)
    try:
        guard = assert_schema_migrated(engine)
    finally:
        engine.dispose()
    assert guard["migration_count"] == len(migrate.MIGRATIONS)
    assert guard["bootstrap_backup_path"] == migrate.FRESH_DATABASE_NO_BACKUP

    connection = sqlite3.connect(database)
    try:
        rows = connection.execute(
            "SELECT version, backup_path FROM schema_migrations ORDER BY version"
        ).fetchall()
        bootstrap = connection.execute(
            "SELECT backup_path FROM schema_migration_bootstrap WHERE id=1"
        ).fetchone()[0]
    finally:
        connection.close()

    assert len(rows) == len(migrate.MIGRATIONS)
    assert all(backup_path is None for _, backup_path in rows)
    assert bootstrap == migrate.FRESH_DATABASE_NO_BACKUP
    assert migrate._bootstrap_record_exists(database)


def test_fresh_database_registration_rejects_incomplete_orm_schema(tmp_path):
    database = tmp_path / "incomplete.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE stocks (code TEXT PRIMARY KEY)")
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(RuntimeError, match="缺少 ORM 表"):
        migrate.register_fresh_database(database)


def test_fresh_database_registration_is_not_allowed_to_overwrite_registry(tmp_path):
    database = tmp_path / "already-registered.db"
    engine = create_database_engine(database, create_parent=True)
    try:
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()
    migrate.register_fresh_database(database)

    with pytest.raises(RuntimeError, match="已存在迁移登记"):
        migrate.register_fresh_database(database)
