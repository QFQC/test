from datetime import date, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, DataQuality, DailyBar, Stock, StockPublicEvent
from ashare.data import stock_risk_information_api as api


@pytest.fixture
def risk_store(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        Stock.__table__, DailyBar.__table__, DataQuality.__table__, StockPublicEvent.__table__
    ])
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "SessionLocal", factory)
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 23, 0, 0))
    session = factory()
    session.add(Stock(code="sh600000", name="浦发银行", market="sh",
                      listing_status="active"))
    session.add(DailyBar(code="sh600000", trade_date=date(2026, 12, 21),
                         open=10, high=10, low=9, close=9.5, volume=100,
                         amount=950, source="baostock", adjust_type="none",
                         quality_status="passed", collected_at=datetime(2026, 12, 22),
                         is_st=1, tradestatus=0))
    session.add(DataQuality(code="sh600000", trade_date=date(2026, 12, 21),
                            source="baostock", adjust_type="none",
                            quality_status="passed", checked_at=datetime(2026, 12, 22)))
    session.commit()
    session.close()
    yield engine
    engine.dispose()


def _endpoint():
    router = api.build_router(lambda: {"id": "owner-a", "role": "user"})
    return next(route.endpoint for route in router.routes
                if route.path == "/api/v1/stocks/{code}/risk-information")


def test_risk_information_uses_quality_approved_persisted_evidence(risk_store):
    result = _endpoint()("sh600000", user={"id": "owner-a"})
    assert result["code"] == "sh600000"
    assert result["latest_market_trade_date"] == "2026-12-21"
    assert result["complete"] is False  # major abnormal-event source is unsupported
    by_code = {item["code"]: item for item in result["risks"]}
    assert by_code["st"]["status"] == "present"
    assert by_code["suspension"]["status"] == "present"
    assert by_code["major_abnormal_events"]["status"] == "unsupported"


def test_risk_information_fails_closed_when_quality_is_missing(risk_store):
    session = api.SessionLocal()
    session.query(DataQuality).delete()
    session.commit()
    session.close()
    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}
    assert by_code["market_data_quality"]["status"] == "unverified"
    assert "st" not in by_code
    assert "suspension" not in by_code


def test_risk_information_fails_closed_if_any_matching_quality_record_failed(risk_store):
    session = api.SessionLocal()
    session.add(DataQuality(code="sh600000", trade_date=date(2026, 12, 21),
                            source="baostock", adjust_type="none",
                            quality_status="failed", checked_at=datetime(2026, 12, 22, 0, 1)))
    session.commit()
    session.close()
    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}
    assert result["quality_status"] == "failed"
    assert by_code["market_data_quality"]["status"] == "unverified"
    assert "st" not in by_code
    assert "suspension" not in by_code


def test_risk_information_uses_latest_quality_check_not_stale_failure(risk_store):
    session = api.SessionLocal()
    session.add(DataQuality(code="sh600000", trade_date=date(2026, 12, 21),
                            source="baostock", adjust_type="none",
                            quality_status="failed", checked_at=datetime(2026, 12, 22, 0, 1)))
    session.add(DataQuality(code="sh600000", trade_date=date(2026, 12, 21),
                            source="baostock", adjust_type="none",
                            quality_status="passed", checked_at=datetime(2026, 12, 22, 0, 2)))
    session.commit()
    session.close()
    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}
    assert result["quality_status"] == "passed"
    assert by_code["st"]["status"] == "present"
    assert by_code["suspension"]["status"] == "present"


def test_risk_information_rejects_ambiguous_same_day_bars(risk_store):
    session = api.SessionLocal()
    session.add(DailyBar(code="sh600000", trade_date=date(2026, 12, 21),
                         open=10, high=11, low=9, close=10.5, volume=120,
                         amount=1260, source="other_provider", adjust_type="none",
                         quality_status="passed", collected_at=datetime(2026, 12, 22),
                         is_st=0, tradestatus=1))
    session.commit()
    session.close()
    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}
    assert result["quality_status"] == "ambiguous"
    assert by_code["market_data_quality"]["status"] == "ambiguous"
    assert "st" not in by_code
    assert "suspension" not in by_code


def test_risk_information_requires_auth_and_known_stock(risk_store):
    endpoint = _endpoint()
    with pytest.raises(HTTPException) as unauthenticated:
        endpoint("sh600000", user={})
    assert unauthenticated.value.status_code == 401
    with pytest.raises(HTTPException) as missing:
        endpoint("sh600001", user={"id": "owner-a"})
    assert missing.value.status_code == 404



def test_risk_information_excludes_future_dated_market_bars(risk_store, monkeypatch):
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 23, 59))
    session = api.SessionLocal()
    session.add(DailyBar(code="sh600000", trade_date=date(2026, 12, 23),
                         open=20, high=21, low=19, close=20.5, volume=200,
                         amount=4100, source="baostock", adjust_type="none",
                         quality_status="passed", is_st=0, tradestatus=1))
    session.add(DataQuality(code="sh600000", trade_date=date(2026, 12, 23),
                            source="baostock", adjust_type="none",
                            quality_status="passed", checked_at=datetime(2026, 12, 22)))
    session.commit()
    session.close()
    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}
    assert result["latest_market_trade_date"] == "2026-12-21"
    assert by_code["st"]["status"] == "present"
    assert by_code["suspension"]["status"] == "present"

def test_risk_information_uses_one_point_in_time_cutoff_per_request(risk_store, monkeypatch):
    from datetime import datetime

    calls = []
    def clock():
        calls.append(len(calls))
        return datetime(2026, 12, 22, 23, 59) if len(calls) == 1 else datetime(2026, 12, 23, 0, 1)

    monkeypatch.setattr(api, "now_shanghai_naive", clock)
    result = _endpoint()("sh600000", user={"id": "owner-a"})

    assert result["as_of"] == "2026-12-22T23:59:00"
    assert result["latest_market_trade_date"] == "2026-12-21"
    assert len(calls) == 1



def test_risk_information_ignores_future_quality_checks(risk_store, monkeypatch):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 0, 1),
    ))
    session.commit()
    session.close()
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 0, 0))

    result = _endpoint()("sh600000", user={"id": "owner-a"})

    assert result["quality_status"] == "passed"
    by_code = {item["code"]: item for item in result["risks"]}
    assert by_code["st"]["status"] == "present"


def test_risk_information_fails_closed_for_invalid_ohlc_even_when_quality_passed(risk_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        DailyBar.high: 8,
    })
    session.commit()
    session.close()

    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}
    assert by_code["market_data_quality"]["status"] == "unverified"
    assert "st" not in by_code
    assert "suspension" not in by_code


@pytest.mark.parametrize("invalid_status", ["passed\u202e", "unknown", None])
def test_risk_information_does_not_expose_unsupported_quality_status(risk_store, invalid_status):
    session = api.SessionLocal()
    session.query(DataQuality).update({DataQuality.quality_status: invalid_status})
    session.commit()
    session.close()

    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}
    assert result["quality_status"] == "invalid"
    assert by_code["market_data_quality"]["status"] == "unverified"
    assert "st" not in by_code
    assert "suspension" not in by_code


@pytest.mark.parametrize("value", [True, False, "1", "0", 1.0, None, 2, -1])
def test_risk_information_binary_flags_reject_noncanonical_values(value):
    assert api._binary_flag(value) is None


@pytest.mark.parametrize("value", [0, 1])
def test_risk_information_binary_flags_accept_exact_integer_values(value):
    assert api._binary_flag(value) == value



@pytest.mark.parametrize("field,value", [
    ("volume", -1),
    ("amount", -1),
    ("volume", float("inf")),
    ("amount", float("inf")),
])
def test_risk_information_fails_closed_for_invalid_market_activity(risk_store, field, value):
    session = api.SessionLocal()
    column = getattr(DailyBar, field)
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        column: value,
    })
    session.commit()
    session.close()

    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}

    assert by_code["market_data_quality"]["status"] == "unverified"
    assert "st" not in by_code
    assert "suspension" not in by_code


@pytest.mark.parametrize("blank_source", ["", "   "])
def test_risk_information_rejects_blank_provider_source_even_when_quality_passed(
    risk_store, blank_source,
):
    session = api.SessionLocal()
    session.query(DailyBar).filter_by(code="sh600000").update({
        DailyBar.source: blank_source,
    })
    session.query(DataQuality).filter_by(code="sh600000").update({
        DataQuality.source: blank_source,
    })
    session.commit()
    session.close()

    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}

    assert result["quality_status"] == "invalid"
    assert by_code["market_data_quality"]["status"] == "unverified"
    assert "st" not in by_code
    assert "suspension" not in by_code


@pytest.mark.parametrize("invalid_source", ["bad\x00source", "provider\u202eevil"])
def test_risk_information_rejects_controlled_or_bidi_provider_source(risk_store, invalid_source):
    session = api.SessionLocal()
    session.query(DailyBar).filter_by(code="sh600000").update({DailyBar.source: invalid_source})
    session.query(DataQuality).filter_by(code="sh600000").update({DataQuality.source: invalid_source})
    session.commit()
    session.close()

    result = _endpoint()("sh600000", user={"id": "owner-a"})
    by_code = {item["code"]: item for item in result["risks"]}
    assert result["quality_status"] == "invalid"
    assert by_code["market_data_quality"]["status"] == "unverified"
    assert "st" not in by_code
    assert "suspension" not in by_code
