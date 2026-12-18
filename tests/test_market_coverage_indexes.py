import sqlite3

import pytest

import upgrade_market_coverage_indexes as migration


def _create_database(path):
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE daily_bars (
                id INTEGER PRIMARY KEY,
                code TEXT NOT NULL,
                trade_date DATE NOT NULL,
                source TEXT NOT NULL,
                adjust_type TEXT NOT NULL
            );
            CREATE TABLE data_quality (
                id INTEGER PRIMARY KEY,
                code TEXT NOT NULL,
                trade_date DATE NOT NULL,
                source TEXT NOT NULL,
                adjust_type TEXT NOT NULL,
                quality_status TEXT NOT NULL
            );
            CREATE TABLE trade_calendar (
                id INTEGER PRIMARY KEY,
                market TEXT NOT NULL,
                trade_date DATE NOT NULL,
                is_open INTEGER NOT NULL
            );
            INSERT INTO daily_bars VALUES
                (1, 'sh600000', '2026-12-18', 'baostock', 'qfq');
            INSERT INTO data_quality VALUES
                (1, 'sh600000', '2026-12-18', 'baostock', 'qfq', 'passed');
            INSERT INTO trade_calendar VALUES
                (1, 'SH', '2026-12-18', 1);
            """
        )
        connection.commit()
    finally:
        connection.close()


def test_market_coverage_index_migration_creates_verified_composite_indexes(
    tmp_path,
):
    database = tmp_path / "market.db"
    _create_database(database)

    backup = migration.upgrade(database)

    assert backup.is_file()
    connection = sqlite3.connect(database)
    try:
        for index_name, (_, expected_columns) in migration.INDEXES.items():
            row = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name=?",
                (index_name,),
            ).fetchone()
            assert row is not None
            actual_columns = [
                item[2]
                for item in connection.execute(
                    f"PRAGMA index_info({index_name})"
                ).fetchall()
            ]
            assert actual_columns == list(expected_columns)
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        connection.close()


def test_market_coverage_index_migration_is_idempotent(tmp_path):
    database = tmp_path / "market.db"
    _create_database(database)

    migration.upgrade(database)
    migration.upgrade(database)

    connection = sqlite3.connect(database)
    try:
        names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert set(migration.INDEXES).issubset(names)
        for index_name, (_, expected_columns) in migration.INDEXES.items():
            assert [
                row[2]
                for row in connection.execute(
                    f"PRAGMA index_info({index_name})"
                ).fetchall()
            ] == list(expected_columns)
    finally:
        connection.close()


def test_market_coverage_index_migration_rejects_missing_tables_without_backup(
    tmp_path,
):
    database = tmp_path / "incomplete.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE daily_bars (id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()

    with pytest.raises(RuntimeError, match="数据表不存在"):
        migration.upgrade(database)

    assert not (tmp_path / "backups").exists()
