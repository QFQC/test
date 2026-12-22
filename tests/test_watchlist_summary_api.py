from datetime import date, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, DataQuality, DailyBar, Stock
from ashare.data import watchlist_summary_api as api


@pytest.fixture
def watchlist_store(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        Stock.__table__, DailyBar.__table__, DataQuality.__table__,
    ])
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE user_watchlists (
                id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL
            )
        """))
        conn.execute(text("""
            CREATE TABLE user_watchlist_stocks (
                id INTEGER PRIMARY KEY, watchlist_id INTEGER NOT NULL,
                stock_code TEXT NOT NULL, created_at DATETIME
            )
        """))
        conn.execute(text("INSERT INTO user_watchlists(id,user_id,name) VALUES (1,'u1','自选')"))
        conn.execute(text("INSERT INTO user_watchlists(id,user_id,name) VALUES (2,'u2','他人')"))
        conn.execute(text("INSERT INTO user_watchlist_stocks(id,watchlist_id,stock_code) VALUES (1,1,'sh600000')"))
        conn.execute(text("INSERT INTO user_watchlist_stocks(id,watchlist_id,stock_code) VALUES (2,1,'sh600001')"))
        conn.execute(text("INSERT INTO user_watchlist_stocks(id,watchlist_id,stock_code) VALUES (3,2,'sh600002')"))
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "SessionLocal", factory)
    session = factory()
    session.add_all([
        Stock(code="sh600000", name="A", market="SH", industry="银行", listing_status="listed"),
        Stock(code="sh600001", name="B", market="SH", industry="银行", listing_status="listed"),
        Stock(code="sh600002", name="C", market="SH", industry="银行", listing_status="listed"),
    ])
    session.add(DailyBar(
        code="sh600000", trade_date=date(2026, 12, 21), open=10, high=11,
        low=9, close=11, volume=100, amount=1000, preclose=10, pct_chg=10,
        source="baostock", adjust_type="none", quality_status="passed",
    ))
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="passed", checked_at=datetime(2026, 12, 22),
    ))
    session.add(DailyBar(
        code="sh600001", trade_date=date(2026, 12, 21), open=10, high=11,
        low=9, close=9, volume=100, amount=1000, preclose=10, pct_chg=-10,
        source="baostock", adjust_type="none", quality_status="passed",
    ))
    session.add(DataQuality(
        code="sh600001", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed", checked_at=datetime(2026, 12, 22),
    ))
    session.commit()
    session.close()
    yield engine
    engine.dispose()


def _endpoint():
    router = api.build_router(lambda: {"id": "u1"})
    return next(route.endpoint for route in router.routes
                if route.path == "/api/v1/watchlists/{watchlist_id}/summary")


def test_watchlist_summary_only_exposes_quality_approved_prices(watchlist_store):
    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    assert result["summary"]["total"] == 2
    assert result["summary"]["available"] == 1
    assert result["summary"]["unverified"] == 1
    by_code = {item["code"]: item for item in result["items"]}
    assert by_code["sh600000"]["pct_change"] == 10
    assert "close" not in by_code["sh600001"]


def test_watchlist_summary_is_owner_scoped(watchlist_store):
    with pytest.raises(HTTPException) as exc:
        _endpoint()(watchlist_id=2, user={"id": "u1"})
    assert exc.value.status_code == 404



def test_watchlist_summary_rejects_multiple_sources_for_latest_date(watchlist_store):
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sh600000", trade_date=date(2026, 12, 21), open=10, high=12,
        low=9, close=12, volume=100, amount=1000, preclose=10, pct_chg=20,
        source="other-provider", adjust_type="none", quality_status="passed",
    ))
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    item = next(row for row in result["items"] if row["code"] == "sh600000")
    assert item["status"] == "unverified"
    assert item["reason"] == "ambiguous_market_sources"
    assert "close" not in item


def test_watchlist_summary_rejects_infinite_pct_change(watchlist_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        DailyBar.pct_chg: float("inf"),
    })
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    item = next(row for row in result["items"] if row["code"] == "sh600000")
    assert item["status"] == "unverified"
    assert item["reason"] == "invalid_pct_change"
    assert "close" not in item


def test_watchlist_summary_uses_latest_quality_check_after_historical_failure(watchlist_store):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600001", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 22, 1, 0),
    ))
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    item = next(row for row in result["items"] if row["code"] == "sh600001")
    assert item["status"] == "available"
    assert item["pct_change"] == -10


def test_watchlist_summary_latest_failed_quality_check_still_fails_closed(watchlist_store):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 23, 1, 0),
    ))
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    item = next(row for row in result["items"] if row["code"] == "sh600000")
    assert item["status"] == "unverified"
    assert item["reason"] == "quality_missing_or_failed"


def test_watchlist_summary_excludes_future_dated_bars(watchlist_store, monkeypatch):
    monkeypatch.setattr(
        api, "now_shanghai_naive",
        lambda: datetime(2026, 12, 22, 12, 0, 0),
    )
    session = api.SessionLocal()
    session.execute(text(
        "INSERT INTO user_watchlist_stocks(id,watchlist_id,stock_code) VALUES (4,1,'sh600003')"
    ))
    session.add(Stock(
        code="sh600003", name="Future only", market="SH",
        industry="银行", listing_status="listed",
    ))
    session.add(DailyBar(
        code="sh600000", trade_date=date(2026, 12, 23), open=10, high=12,
        low=9, close=12, volume=100, amount=1200, preclose=10, pct_chg=20,
        source="baostock", adjust_type="none", quality_status="passed",
    ))
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 23), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 24),
    ))
    session.add(DailyBar(
        code="sh600003", trade_date=date(2026, 12, 23), open=10, high=12,
        low=9, close=12, volume=100, amount=1200, preclose=10, pct_chg=20,
        source="baostock", adjust_type="none", quality_status="passed",
    ))
    session.add(DataQuality(
        code="sh600003", trade_date=date(2026, 12, 23), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 24),
    ))
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    by_code = {item["code"]: item for item in result["items"]}
    assert by_code["sh600000"]["trade_date"] == "2026-12-21"
    assert by_code["sh600000"]["pct_change"] == 10
    assert by_code["sh600003"]["status"] == "missing"
    assert by_code["sh600003"]["reason"] == "missing_unadjusted_bar"


def test_watchlist_summary_numeric_conversion_rejects_float_overflow_and_infinity():
    from decimal import Decimal

    assert api._finite_float(Decimal("12.5")) == 12.5
    assert api._finite_float(Decimal("1e10000")) is None
    assert api._finite_float(Decimal("Infinity")) is None
    assert api._finite_float(Decimal("NaN")) is None


def test_watchlist_summary_uses_one_point_in_time_cutoff_per_request(
    watchlist_store, monkeypatch,
):
    calls = []

    def clock():
        calls.append(len(calls))
        return datetime(2026, 12, 22, 23, 59) if len(calls) == 0 else datetime(2026, 12, 23, 0, 1)

    monkeypatch.setattr(api, "now_shanghai_naive", clock)
    result = _endpoint()(watchlist_id=1, user={"id": "u1"})

    assert result["summary"]["latest_trade_date"] == "2026-12-21"
    assert len(calls) == 1


@pytest.mark.parametrize("field,value", [("high", 9), ("low", 11), ("open", 12), ("close", 12)])
def test_watchlist_summary_rejects_inconsistent_ohlc(watchlist_store, field, value):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter_by(code="sh600000").one()
    setattr(bar, field, value)
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    item = next(row for row in result["items"] if row["code"] == "sh600000")
    assert item["status"] == "unverified"
    assert item["reason"] == "invalid_close"


def test_watchlist_summary_ignores_future_quality_checks_for_same_bar(
    watchlist_store, monkeypatch,
):
    monkeypatch.setattr(
        api, "now_shanghai_naive",
        lambda: datetime(2026, 12, 22, 12, 0, 0),
    )
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 23, 1, 0),
    ))
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    item = next(row for row in result["items"] if row["code"] == "sh600000")
    assert item["status"] == "available"
    assert item["pct_change"] == 10


def test_watchlist_summary_captures_point_in_time_before_database_reads(monkeypatch):
    from datetime import datetime

    calls = []

    def clock():
        calls.append("clock")
        return datetime(2026, 12, 22, 10, 0)

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params=None):
            calls.append("database")
            class Result:
                def mappings(self):
                    return self
                def first(self):
                    return {"id": 1, "name": "自选"}
            return Result()
        def close(self):
            pass

    monkeypatch.setattr(api, "now_shanghai_naive", clock)
    monkeypatch.setattr(api, "SessionLocal", Session)
    with pytest.raises(Exception):
        _endpoint()(watchlist_id=1, user={"id": "u1"})

    assert calls[0] == "clock"
    assert calls[1] == "database"


@pytest.mark.parametrize(
    "field,value",
    [("volume", -1), ("amount", -1), ("volume", float("inf")), ("amount", float("nan"))],
)
def test_watchlist_summary_rejects_invalid_market_activity(watchlist_store, field, value):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter_by(code="sh600000").one()
    setattr(bar, field, value)
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    item = next(row for row in result["items"] if row["code"] == "sh600000")

    assert item["status"] == "unverified"
    assert item["reason"] == "invalid_market_activity"
    assert "close" not in item

def test_watchlist_summary_marks_return_arithmetic_overflow_unverified(
    watchlist_store,
):
    from decimal import Overflow, localcontext

    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        DailyBar.pct_chg: None,
        DailyBar.close: 10,
        DailyBar.preclose: 1e-20,
    })
    session.commit()
    session.close()

    with localcontext() as context:
        context.Emax = 8
        context.traps[Overflow] = True
        result = _endpoint()(watchlist_id=1, user={"id": "u1"})

    item = next(row for row in result["items"] if row["code"] == "sh600000")
    assert item["status"] == "unverified"
    assert item["reason"] == "invalid_pct_change"
    assert "close" not in item
    assert "pct_change" not in item



@pytest.mark.parametrize("source", ["", "   ", None])
def test_watchlist_summary_rejects_missing_market_source_provenance(
    watchlist_store, source,
):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        DailyBar.source: source,
    })
    session.query(DataQuality).filter(DataQuality.code == "sh600000").update({
        DataQuality.source: source,
    })
    session.commit()
    session.close()

    result = _endpoint()(watchlist_id=1, user={"id": "u1"})
    item = next(row for row in result["items"] if row["code"] == "sh600000")
    assert item["status"] == "unverified"
    assert item["reason"] == "invalid_market_source"
    assert "close" not in item
    assert "pct_change" not in item
