from datetime import date

import pandas as pd
import pytest
from sqlalchemy import inspect, select

from ashare.data.storage import upsert_daily_bars
from ashare.database import DataQuality, DailyBar, SessionLocal, engine


def _frame(close=10.2):
    return pd.DataFrame([{
        "code": "sh600000",
        "trade_date": date(2026, 12, 16),
        "open": 10.0,
        "high": max(10.5, close + 0.2),
        "low": 9.8,
        "close": close,
        "volume": 10000.0,
        "amount": close * 10000,
        "source": "baostock",
        "adjust_type": "qfq",
    }])


def test_daily_bar_model_declares_upsert_identity_constraint():
    constraints = inspect(engine).get_unique_constraints("daily_bars")
    columns = {
        tuple(item["column_names"])
        for item in constraints
    }
    assert ("code", "trade_date", "adjust_type", "source") in columns


def test_daily_bar_upsert_inserts_then_updates_existing_identity():
    session = SessionLocal()
    try:
        with session.begin():
            first = upsert_daily_bars(_frame(close=10.2), session=session)
        assert first == {"processed": 1, "inserted": 1, "updated": 0}

        with session.begin():
            second = upsert_daily_bars(_frame(close=10.8), session=session)
        assert second == {"processed": 1, "inserted": 0, "updated": 1}

        row = session.execute(
            select(DailyBar).where(
                DailyBar.code == "sh600000",
                DailyBar.trade_date == date(2026, 12, 16),
                DailyBar.source == "baostock",
                DailyBar.adjust_type == "qfq",
            )
        ).scalar_one()
        assert row.close == 10.8
        assert session.query(DailyBar).count() == 1
    finally:
        session.close()


def test_daily_bar_upsert_respects_callers_transaction_rollback():
    session = SessionLocal()
    try:
        try:
            with session.begin():
                upsert_daily_bars(_frame(), session=session)
                raise RuntimeError("force rollback")
        except RuntimeError as exc:
            assert str(exc) == "force rollback"

        assert session.query(DailyBar).count() == 0
    finally:
        session.close()


def test_daily_bar_revision_invalidates_matching_quality_audit_atomically():
    session = SessionLocal()
    identity = {
        "code": "sh600000",
        "trade_date": date(2026, 12, 16),
        "source": "baostock",
        "adjust_type": "qfq",
    }
    try:
        with session.begin():
            upsert_daily_bars(_frame(close=10.2), session=session)
            session.add(DataQuality(
                **identity,
                quality_status="passed",
                checks_json='{"ohlc_relationship": true}',
                issues_json="[]",
            ))
        with session.begin():
            upsert_daily_bars(_frame(close=10.8), session=session)

        audit = session.query(DataQuality).filter_by(**identity).one()
        assert audit.quality_status == "pending"
        assert audit.checks_json is None
        assert audit.issues_json is None
        assert audit.checked_at is None
    finally:
        session.close()


def test_daily_bar_revision_and_quality_invalidation_roll_back_together():
    session = SessionLocal()
    identity = {
        "code": "sh600000",
        "trade_date": date(2026, 12, 16),
        "source": "baostock",
        "adjust_type": "qfq",
    }
    try:
        with session.begin():
            upsert_daily_bars(_frame(close=10.2), session=session)
            session.add(DataQuality(
                **identity,
                quality_status="passed",
                checks_json='{"ohlc_relationship": true}',
                issues_json="[]",
            ))

        with pytest.raises(RuntimeError, match="force rollback"):
            with session.begin():
                upsert_daily_bars(_frame(close=10.8), session=session)
                raise RuntimeError("force rollback")

        bar = session.query(DailyBar).filter_by(
            code=identity["code"],
            trade_date=identity["trade_date"],
            source=identity["source"],
            adjust_type=identity["adjust_type"],
        ).one()
        audit = session.query(DataQuality).filter_by(**identity).one()
        assert bar.close == 10.2
        assert audit.quality_status == "passed"
        assert audit.checks_json == '{"ohlc_relationship": true}'
    finally:
        session.close()


def _legacy_schema_engine(tmp_path):
    from sqlalchemy import create_engine, text

    target = tmp_path / "legacy_schema.db"
    test_engine = create_engine(f"sqlite:///{target.as_posix()}")
    with test_engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE daily_bars (
                id INTEGER PRIMARY KEY,
                code TEXT NOT NULL,
                trade_date DATE NOT NULL,
                adjust_type TEXT NOT NULL,
                source TEXT NOT NULL
            )
        """))
        conn.execute(text("""
            CREATE TABLE data_quality (
                id INTEGER PRIMARY KEY,
                code TEXT,
                trade_date DATE
            )
        """))
        conn.execute(text("""
            CREATE TABLE collect_tasks (
                id INTEGER PRIMARY KEY,
                status TEXT
            )
        """))
    return test_engine


def test_legacy_database_upgrade_creates_daily_bar_unique_index(tmp_path):
    from sqlalchemy import inspect
    from upgrade_db import create_indexes

    test_engine = _legacy_schema_engine(tmp_path)
    try:
        with test_engine.begin() as conn:
            create_indexes(conn)
        indexes = inspect(test_engine).get_indexes("daily_bars")
        assert any(
            item["name"] == "uq_daily_bars_identity" and item["unique"]
            for item in indexes
        )
    finally:
        test_engine.dispose()


def test_legacy_database_upgrade_refuses_duplicate_daily_bar_identity(tmp_path):
    from sqlalchemy import text
    from upgrade_db import create_indexes

    test_engine = _legacy_schema_engine(tmp_path)
    try:
        with test_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO daily_bars(code, trade_date, adjust_type, source)
                VALUES
                    ('sh600000', '2026-12-16', 'qfq', 'baostock'),
                    ('sh600000', '2026-12-16', 'qfq', 'baostock')
            """))
        with pytest.raises(RuntimeError, match="重复行情"):
            with test_engine.begin() as conn:
                create_indexes(conn)
    finally:
        test_engine.dispose()


def test_upgrade_does_not_add_redundant_named_index_to_new_schema():
    from upgrade_db import create_indexes

    with engine.begin() as conn:
        create_indexes(conn)

    indexes = inspect(engine).get_indexes("daily_bars")
    assert not any(
        item["name"] == "uq_daily_bars_identity"
        for item in indexes
    )
    constraints = inspect(engine).get_unique_constraints("daily_bars")
    assert any(
        tuple(item["column_names"]) == (
            "code", "trade_date", "adjust_type", "source"
        )
        for item in constraints
    )
