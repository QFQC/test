from datetime import date

import pandas as pd
import pytest

from ashare.data.data_quality_service import check_daily_bars


def _row(adjust_type="qfq", source="baostock"):
    return {
        "code": "sh600000",
        "trade_date": date(2026, 12, 16),
        "open": 10.0,
        "high": 10.5,
        "low": 9.8,
        "close": 10.2,
        "volume": 10000,
        "amount": 102000,
        "source": source,
        "adjust_type": adjust_type,
    }


def test_quality_duplicate_identity_includes_source_and_adjust_type():
    frame = pd.DataFrame([
        _row(adjust_type="qfq"),
        _row(adjust_type="hfq"),
        _row(source="another_source", adjust_type="qfq"),
    ])
    result = check_daily_bars(frame, persist=False)
    assert result["total"] == 3
    assert result["passed"] == 3
    assert result["failed"] == 0


def test_quality_flags_duplicate_same_composite_identity():
    frame = pd.DataFrame([
        _row(adjust_type="qfq"),
        _row(adjust_type="qfq"),
    ])
    result = check_daily_bars(frame, persist=False)
    assert result["total"] == 2
    assert result["passed"] == 0
    assert result["failed"] == 2
    assert all(
        "股票代码与交易日期存在重复记录" in row["issues"]
        for row in result["results"]
    )



def test_quality_rejects_null_identifiers_including_pandas_nan():
    frame = pd.DataFrame([
        {**_row(), "code": float("nan")},
        {**_row(), "source": None},
        {**_row(), "adjust_type": float("nan")},
    ])

    result = check_daily_bars(frame, persist=False)

    assert result["failed"] == 3
    assert all(item["quality_status"] == "failed" for item in result["results"])
    assert "股票代码为空" in result["results"][0]["issues"]
    assert "数据源为空" in result["results"][1]["issues"]
    assert "复权类型为空" in result["results"][2]["issues"]



def test_duplicate_identity_is_reported_separately_from_required_fields():
    import json

    from ashare.database import DataQuality, SessionLocal

    frame = pd.DataFrame([_row(), _row()])
    session = SessionLocal()
    try:
        with session.begin():
            result = check_daily_bars(frame, session=session)

        records = session.query(DataQuality).order_by(DataQuality.id).all()
        assert result["failed"] == 2
        assert len(records) == 2
        for record in records:
            checks = json.loads(record.checks_json)
            assert checks["duplicate_identity"] is False
            assert checks["required_fields"] is True
    finally:
        session.close()





def test_quality_persistence_runs_lease_hook_before_database_writes():
    from sqlalchemy import event
    from ashare.database import DataQuality, SessionLocal

    frame = pd.DataFrame([{
        **_row(),
        "code": "leasefence001",
        "trade_date": date(2026, 12, 17),
    }])
    session = SessionLocal()
    events = []

    def before_persist():
        events.append("lease")

    def capture_sql(connection, cursor, statement, parameters, context, executemany):
        normalized = statement.lstrip().upper()
        if normalized.startswith(("INSERT INTO DATA_QUALITY", "UPDATE DATA_QUALITY")):
            events.append("write")

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        with session.begin():
            result = check_daily_bars(
                frame,
                session=session,
                before_persist=before_persist,
            )
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)
        session.close()

    assert result["total"] == 1
    assert events[0] == "lease"
    assert "write" in events
    assert events.index("lease") < events.index("write")


def test_quality_persistence_does_not_write_when_lease_hook_fails():
    from ashare.database import DataQuality, SessionLocal

    code = "leasefence002"
    frame = pd.DataFrame([{
        **_row(),
        "code": code,
        "trade_date": date(2026, 12, 17),
    }])
    session = SessionLocal()
    try:
        with pytest.raises(RuntimeError, match="lease lost"):
            with session.begin():
                check_daily_bars(
                    frame,
                    session=session,
                    before_persist=lambda: (_ for _ in ()).throw(
                        RuntimeError("lease lost")
                    ),
                )
        assert session.query(DataQuality).filter_by(code=code).count() == 0
    finally:
        session.close()


def test_quality_persistence_uses_bounded_bulk_identity_lookups(monkeypatch):
    from sqlalchemy import event
    from ashare.database import SessionLocal

    frame = pd.DataFrame([
        {
            **_row(),
            "code": f"v{index:07d}",
            "trade_date": date(2026, 12, 16),
        }
        for index in range(450)
    ])
    session = SessionLocal()
    statements = []

    def capture_sql(connection, cursor, statement, parameters, context, executemany):
        normalized = statement.lstrip().upper()
        if normalized.startswith("SELECT") and "DATA_QUALITY" in normalized:
            statements.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        result = check_daily_bars(frame, session=session)
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)
        session.rollback()
        session.close()

    assert result["total"] == 450
    assert result["passed"] == 450
    assert all(item["persisted"] for item in result["results"])
    # 450 distinct identities are resolved in chunks of 200, not 450 SELECTs.
    assert len(statements) == 3

def test_quality_rejects_malformed_trade_date_suffix_instead_of_truncating():
    frame = pd.DataFrame([
        {**_row(), "trade_date": "2026-12-16garbage"},
        {**_row(), "trade_date": "2026-12-16 12:30:00 trailing"},
        {**_row(), "trade_date": "not-a-date"},
    ])

    result = check_daily_bars(frame, persist=False)

    assert result["total"] == 3
    assert result["failed"] == 3
    assert all(item["trade_date"] is None for item in result["results"])
    assert all("交易日期格式无效" in item["issues"] for item in result["results"])


def test_quality_accepts_complete_iso_date_and_timestamp_strings():
    frame = pd.DataFrame([
        {**_row(), "trade_date": "2026-12-16"},
        {**_row(), "code": "sh600001", "trade_date": "2026-12-16T15:00:00"},
    ])

    result = check_daily_bars(frame, persist=False)

    assert result["total"] == 2
    assert result["passed"] == 2
    assert result["failed"] == 0
    assert all(item["trade_date"] == date(2026, 12, 16) for item in result["results"])


def test_quality_audit_does_not_pass_stale_bar_snapshot():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from ashare import database
    from ashare.data.storage import upsert_daily_bars
    from ashare.database import DailyBar, DataQuality

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    stale = _row()
    current = {**stale, "close": 10.4, "high": 10.6, "amount": 104000}
    try:
        with session.begin():
            upsert_daily_bars(pd.DataFrame([current]), session=session)
        with session.begin():
            result = check_daily_bars(pd.DataFrame([stale]), session=session)

        audit = session.query(DataQuality).filter_by(
            code=stale["code"],
            trade_date=stale["trade_date"],
            source=stale["source"],
            adjust_type=stale["adjust_type"],
        ).one()
        assert result["passed"] == 0
        assert result["results"][0]["quality_status"] == "pending"
        assert result["results"][0]["persisted"] is False
        assert audit.quality_status != "passed"
        stored = session.query(DailyBar).filter_by(
            code=stale["code"],
            trade_date=stale["trade_date"],
            source=stale["source"],
            adjust_type=stale["adjust_type"],
        ).one()
        assert stored.close == 10.4
    finally:
        session.close()
        database.Base.metadata.drop_all(engine)
        engine.dispose()
