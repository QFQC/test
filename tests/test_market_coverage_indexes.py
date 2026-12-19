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


def test_market_coverage_index_migration_rejects_name_collision_on_wrong_table(
    tmp_path,
):
    database = tmp_path / "collision.db"
    _create_database(database)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE TABLE unrelated (trade_date DATE, source TEXT, "
            "adjust_type TEXT, code TEXT)"
        )
        connection.execute(
            "CREATE INDEX idx_daily_bars_coverage "
            "ON unrelated(trade_date, source, adjust_type, code)"
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(RuntimeError, match="覆盖率索引验证失败"):
        migration.upgrade(database)

    connection = sqlite3.connect(database)
    try:
        # The conflicting object is untouched and newly-created companion
        # indexes are rolled back with the failed migration transaction.
        assert connection.execute(
            "SELECT tbl_name FROM sqlite_master "
            "WHERE type='index' AND name='idx_daily_bars_coverage'"
        ).fetchone()[0] == "unrelated"
        assert connection.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type='index' AND name='idx_data_quality_coverage'"
        ).fetchone() is None
        assert connection.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type='index' AND name='idx_trade_calendar_open_date'"
        ).fetchone() is None
    finally:
        connection.close()


def test_market_coverage_index_migration_rejects_partial_index_collision(
    tmp_path,
):
    database = tmp_path / "partial.db"
    _create_database(database)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE INDEX idx_daily_bars_coverage "
            "ON daily_bars(trade_date, source, adjust_type, code) "
            "WHERE code = 'sh600000'"
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(RuntimeError, match="覆盖率索引验证失败"):
        migration.upgrade(database)


def test_fresh_orm_schema_declares_the_same_coverage_indexes():
    from sqlalchemy import create_engine, inspect

    from ashare.database import Base

    engine = create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        inspector = inspect(engine)
        for index_name, (table_name, expected_columns) in migration.INDEXES.items():
            indexes = {
                item["name"]: item
                for item in inspector.get_indexes(table_name)
            }
            assert index_name in indexes
            assert indexes[index_name]["column_names"] == list(expected_columns)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
