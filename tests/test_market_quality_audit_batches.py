from datetime import date, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from ashare import database
from ashare.data import market_refresh_service


def test_market_quality_audit_streams_bounded_pages_without_losing_rows(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(market_refresh_service, "SessionLocal", factory)

    session = factory()
    codes = ["sh600000", "sh600001", "sh600002"]
    start = date(2020, 1, 1)
    rows = []
    for code in codes:
        for offset in range(1500):
            day = start + timedelta(days=offset)
            rows.append({
                "code": code,
                "trade_date": day,
                "open": 10.0,
                "high": 10.5,
                "low": 9.5,
                "close": 10.0,
                "volume": 100.0,
                "amount": 1000.0,
                "source": "baostock",
                "adjust_type": "qfq",
            })
    try:
        session.bulk_insert_mappings(database.DailyBar, rows)
        session.commit()
    finally:
        session.close()

    try:
        batches = list(
            market_refresh_service._iter_market_quality_audit_batches(
                [(codes, start, start + timedelta(days=1499), "qfq")],
                batch_size=1000,
                code_batch_size=2,
            )
        )
        assert [len(batch) for batch in batches] == [1000, 1000, 1000, 1000, 500]
        flattened = [
            (row["code"], row["trade_date"])
            for batch in batches
            for row in batch
        ]
        assert len(flattened) == 4500
        assert len(set(flattened)) == 4500
        assert all(len(batch) <= 1000 for batch in batches)
    finally:
        database.Base.metadata.drop_all(engine)
        engine.dispose()


def test_market_quality_audit_rejects_invalid_batch_sizes():
    import pytest

    for kwargs in ({"batch_size": 0}, {"batch_size": True}, {"code_batch_size": -1}):
        with pytest.raises(ValueError, match="batch_size|code_batch_size"):
            list(
                market_refresh_service._iter_market_quality_audit_batches(
                    [], **kwargs
                )
            )
