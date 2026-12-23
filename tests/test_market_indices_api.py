from datetime import date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, DataQuality, DailyBar
from ashare.data import market_indices_api as api


@pytest.fixture
def index_store(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[DailyBar.__table__, DataQuality.__table__])
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "SessionLocal", factory)
    session = factory()
    session.add(DailyBar(
        code="sh000001", trade_date=date(2026, 12, 21),
        open=3900, high=3920, low=3890, close=3910, volume=1000,
        amount=1000000, preclose=3890, pct_chg=None, source="baostock",
        adjust_type="none", quality_status="passed",
    ))
    session.add(DataQuality(
        code="sh000001", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 22),
    ))
    session.commit()
    session.close()
    yield engine
    engine.dispose()


def _endpoint():
    router = api.build_router(lambda: {"id": "reader"})
    return next(route.endpoint for route in router.routes
                if route.path == "/api/v1/market/indices")


def test_market_indices_returns_only_quality_approved_persisted_bars(index_store):
    result = _endpoint()(user={"id": "reader"})
    by_code = {item["code"]: item for item in result["items"]}
    assert by_code["sh000001"]["status"] == "available"
    assert by_code["sh000001"]["close"] == 3910
    assert by_code["sh000001"]["pct_change"] == pytest.approx((3910 / 3890 - 1) * 100)
    assert by_code["sz399001"]["status"] == "unavailable"
    assert result["available_count"] == 1
    assert result["unavailable_count"] == 2


def test_market_indices_fails_closed_if_any_matching_quality_record_failed(index_store):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh000001", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 0, 1),
    ))
    session.commit()
    session.close()
    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")
    assert item["status"] == "unverified"
    assert "close" not in item


def test_market_indices_does_not_use_adjusted_bars(index_store):
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sz399001", trade_date=date(2026, 12, 21),
        open=100, high=101, low=99, close=100, volume=10,
        amount=1000, source="baostock", adjust_type="qfq",
        quality_status="passed",
    ))
    session.commit()
    session.close()
    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sz399001")
    assert item["status"] == "unavailable"
    assert item["reason"] == "missing_daily_bar"


@pytest.mark.parametrize(
    "preclose,expected_status",
    [(0, "unverified"), (-1, "unverified"), (None, "available")],
)
def test_market_indices_requires_positive_previous_close_when_present(index_store, preclose, expected_status):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter(DailyBar.code == "sh000001").one()
    bar.preclose = preclose
    bar.pct_chg = None
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")
    assert item["status"] == expected_status
    if expected_status == "available":
        assert item["pct_change"] is None
    else:
        assert item["reason"] == "invalid_numeric_market_data"
        assert "close" not in item


def test_market_indices_rejects_ambiguous_same_day_provider_bars(index_store):
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sh000001", trade_date=date(2026, 12, 21),
        open=3900, high=3920, low=3890, close=3911, volume=1000,
        amount=1000000, preclose=3890, pct_chg=0.5, source="other-provider",
        adjust_type="none", quality_status="passed",
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")

    assert item["status"] == "unverified"
    assert item["reason"] == "ambiguous_same_day_provider_bars"
    assert "close" not in item


@pytest.mark.parametrize("field,value", [("close", float("inf")), ("pct_chg", float("inf")), ("amount", float("inf"))])
def test_market_indices_rejects_non_finite_numeric_values(index_store, field, value):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter(DailyBar.code == "sh000001").one()
    setattr(bar, field, value)
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")

    assert item["status"] == "unverified"
    assert item["reason"] == "invalid_numeric_market_data"
    assert "close" not in item


def test_market_indices_uses_latest_quality_check_after_historical_failure(index_store):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh000001", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 0, 0),
    ))
    session.add(DataQuality(
        code="sh000001", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 22, 1, 0),
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")
    assert item["status"] == "available"


def test_market_indices_excludes_future_dated_bars_from_latest_snapshot(index_store, monkeypatch):
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 23, 59))
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sh000001", trade_date=date(2026, 12, 23),
        open=4100, high=4120, low=4090, close=4110, volume=1000,
        amount=1000000, preclose=4090, pct_chg=0.5, source="baostock",
        adjust_type="none", quality_status="passed",
    ))
    session.add(DataQuality(
        code="sh000001", trade_date=date(2026, 12, 23), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 22, 1, 0),
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")
    assert item["status"] == "available"
    assert item["trade_date"] == "2026-12-21"
    assert item["close"] == 3910


@pytest.mark.parametrize(
    "field,value",
    [
        ("high", 3899),
        ("low", 3911),
        ("open", 3921),
        ("close", 3921),
    ],
)
def test_market_indices_rejects_inconsistent_ohlc_ranges(index_store, field, value):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter_by(code="sh000001").one()
    setattr(bar, field, value)
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")
    assert item["status"] == "unverified"
    assert item["reason"] == "invalid_numeric_market_data"


def test_market_indices_reads_one_point_in_time_cutoff_per_request(index_store, monkeypatch):
    calls = []
    values = [datetime(2026, 12, 22, 23, 59), datetime(2026, 12, 23, 0, 1)]

    def clock():
        calls.append(True)
        return values[min(len(calls) - 1, 1)]

    monkeypatch.setattr(api, "now_shanghai_naive", clock)
    result = _endpoint()(user={"id": "reader"})

    item = next(row for row in result["items"] if row["code"] == "sh000001")
    assert calls == [True]
    assert item["trade_date"] == "2026-12-21"


def test_market_indices_ignores_quality_checks_after_request_timestamp(index_store, monkeypatch):
    request_as_of = datetime(2026, 12, 22, 10, 0)
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: request_as_of)
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh000001", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 10, 1),
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")

    assert item["status"] == "available"
    assert item["trade_date"] == "2026-12-21"


def test_market_indices_rejects_overflowed_derived_pct_change(index_store):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter(DailyBar.code == "sh000001").one()
    bar.close = 1e308
    bar.open = 1e308
    bar.high = 1e308
    bar.low = 1e308
    bar.preclose = 1e-308
    bar.pct_chg = None
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")
    assert item["status"] == "unverified"
    assert item["reason"] == "invalid_numeric_market_data"
    assert "pct_change" not in item


@pytest.mark.parametrize(
    "value,expected",
    [
        (True, False),
        (False, False),
        (float("inf"), False),
        (float("nan"), False),
        (0, True),
        (12.5, True),
    ],
)
def test_market_index_numeric_validator_rejects_boolean_and_non_finite_values(value, expected):
    assert api._finite_market_number(value) is expected



@pytest.mark.parametrize("invalid_source", ["", "   "])
def test_market_indices_rejects_missing_or_blank_provider_source(index_store, invalid_source):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter_by(code="sh000001").one()
    bar.source = invalid_source
    quality = session.query(DataQuality).filter_by(code="sh000001").one()
    quality.source = invalid_source
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")

    assert item["status"] == "unverified"
    assert item["reason"] == "quality_missing_or_failed"
    assert "close" not in item


def test_market_indices_breaks_equal_timestamp_quality_ties_by_latest_id(index_store):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh000001", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22),
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")

    assert item["status"] == "unverified"
    assert item["reason"] == "quality_missing_or_failed"
    assert "close" not in item


@pytest.mark.parametrize("invalid_source", ["bad\x00source", "provider\u202eevil"])
def test_market_indices_rejects_controlled_or_bidi_provider_source(index_store, invalid_source):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter_by(code="sh000001").one()
    bar.source = invalid_source
    quality = session.query(DataQuality).filter_by(code="sh000001").one()
    quality.source = invalid_source
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    item = next(row for row in result["items"] if row["code"] == "sh000001")
    assert item["status"] == "unverified"
    assert item["reason"] == "quality_missing_or_failed"
    assert "close" not in item
