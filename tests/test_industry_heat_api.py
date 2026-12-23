from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, DataQuality, DailyBar, Stock
from ashare.data import industry_heat_api as api


@pytest.fixture
def industry_store(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        Stock.__table__, DailyBar.__table__, DataQuality.__table__,
    ])
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "SessionLocal", factory)
    session = factory()
    stocks = [
        Stock(code="sh600000", name="A", market="SH", industry="银行",
              listing_status="listed"),
        Stock(code="sh600001", name="B", market="SH", industry="银行",
              listing_status="listed"),
        Stock(code="sz000001", name="C", market="SZ", industry="计算机",
              listing_status="listed"),
    ]
    session.add_all(stocks)
    for code, pct in [("sh600000", 2.0), ("sh600001", -1.0), ("sz000001", 3.0)]:
        session.add(DailyBar(
            code=code, trade_date=date(2026, 12, 21), open=10, high=11,
            low=9, close=10 + pct / 10, volume=100, amount=1000,
            preclose=10, pct_chg=pct, source="baostock",
            adjust_type="none", quality_status="passed",
        ))
        session.add(DataQuality(
            code=code, trade_date=date(2026, 12, 21), source="baostock",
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
                if route.path == "/api/v1/market/industry-heat")


def test_industry_heat_uses_equal_weight_member_returns(industry_store):
    result = _endpoint()(user={"id": "reader"}, limit=30)
    by_name = {row["industry"]: row for row in result["items"]}
    assert by_name["银行"]["members"] == 2
    assert by_name["银行"]["average_pct_change"] == pytest.approx(0.5)
    assert by_name["计算机"]["average_pct_change"] == pytest.approx(3.0)
    assert [item["code"] for item in by_name["银行"]["constituents"]] == [
        "sh600000", "sh600001"
    ]
    assert by_name["银行"]["constituents_truncated"] is False


def test_industry_heat_excludes_failed_quality_evidence(industry_store):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 0, 1),
    ))
    session.commit()
    session.close()
    result = _endpoint()(user={"id": "reader"}, limit=30)
    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 1
    assert bank["average_pct_change"] == pytest.approx(-1.0)


def test_industry_heat_does_not_mix_adjusted_bars(industry_store):
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sh600002", trade_date=date(2026, 12, 21), open=10, high=11,
        low=9, close=12, volume=100, amount=1000, pct_chg=20,
        source="baostock", adjust_type="qfq", quality_status="passed",
    ))
    session.commit()
    session.close()
    result = _endpoint()(user={"id": "reader"}, limit=30)
    assert all(row["industry"] != "未知行业" for row in result["items"])



def test_industry_heat_excludes_security_with_multiple_provider_bars(industry_store):
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sh600000", trade_date=date(2026, 12, 21), open=10, high=12,
        low=9, close=11, volume=100, amount=1000, preclose=10,
        pct_chg=10, source="other-provider", adjust_type="none",
        quality_status="passed",
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)

    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 1
    assert bank["average_pct_change"] == pytest.approx(-1.0)
    assert result["coverage"]["unverified_or_unclassified"] == 1


def test_industry_heat_excludes_infinite_price_change(industry_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        DailyBar.pct_chg: float("inf"),
    })
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)

    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 1
    assert bank["average_pct_change"] == pytest.approx(-1.0)
    assert result["coverage"]["unverified_or_unclassified"] == 1



def test_industry_heat_excludes_overflowed_industry_aggregate(industry_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(
        DailyBar.code.in_(["sh600000", "sh600001"])
    ).update({DailyBar.pct_chg: 1e308}, synchronize_session=False)
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)

    assert all(row["industry"] != "银行" for row in result["items"])
    assert result["coverage"]["unverified_or_unclassified"] == 2



def test_industry_heat_reports_listed_securities_without_daily_bars(industry_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sz000001").delete()
    session.query(DataQuality).filter(DataQuality.code == "sz000001").delete()
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)

    assert result["coverage"]["listed_universe"] == 3
    assert result["coverage"]["bars_on_date"] == 2
    assert result["coverage"]["missing_bars"] == 1
    assert result["coverage"]["unverified_or_unclassified"] == 1


def test_industry_heat_uses_latest_quality_check_after_historical_failure(industry_store):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 0, 0),
    ))
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 22, 1, 0),
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)
    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 2


def test_industry_heat_ignores_future_dated_bars_when_selecting_snapshot_date(industry_store):
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sh600000", trade_date=api.now_shanghai_naive().date() + timedelta(days=1), open=10, high=12,
        low=9, close=11, volume=100, amount=1000, preclose=10,
        pct_chg=10, source="baostock", adjust_type="none",
        quality_status="passed",
    ))
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 23), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 22, 1, 0),
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)
    assert result["trade_date"] == "2026-12-21"
    assert result["coverage"]["bars_on_date"] == 3


@pytest.mark.parametrize(
    "field,value",
    [
        ("open", 12),
        ("high", 9),
        ("low", 11),
        ("close", 12),
        ("volume", float("inf")),
        ("amount", -1),
    ],
)
def test_industry_heat_excludes_invalid_ohlcv_constituents(
    industry_store, field, value,
):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter_by(code="sh600000").one()
    setattr(bar, field, value)
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)
    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 1
    assert bank["constituents"][0]["code"] == "sh600001"
    assert result["coverage"]["unverified_or_unclassified"] >= 1


def test_industry_heat_fails_closed_when_derived_return_overflows(industry_store):
    from decimal import Overflow, localcontext

    session = api.SessionLocal()
    session.query(DailyBar).filter_by(code="sh600000").update({
        DailyBar.open: 1_000_000_000,
        DailyBar.high: 1_000_000_000,
        DailyBar.low: 1_000_000_000,
        DailyBar.close: 1_000_000_000,
        DailyBar.preclose: 0.000000001,
        DailyBar.pct_chg: None,
    })
    session.commit()
    session.close()

    with localcontext() as context:
        context.Emax = 8
        context.traps[Overflow] = True
        result = _endpoint()(user={"id": "reader"}, limit=30)

    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 1
    assert bank["constituents"][0]["code"] == "sh600001"
    assert result["coverage"]["unverified_or_unclassified"] == 1


def test_industry_heat_ignores_future_quality_checks(industry_store, monkeypatch):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 0, 1),
    ))
    session.commit()
    session.close()
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 0, 0))

    result = _endpoint()(user={"id": "reader"}, limit=30)

    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 2


def test_industry_heat_excludes_overflowed_derived_return(industry_store):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter_by(code="sh600000").one()
    bar.open = 1_000_000_000
    bar.high = 1_000_000_000
    bar.low = 1_000_000_000
    bar.close = 1_000_000_000
    bar.preclose = 1e-308
    bar.pct_chg = None
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)
    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 1
    assert bank["constituents"][0]["code"] == "sh600001"
    assert result["coverage"]["unverified_or_unclassified"] == 1


def test_industry_heat_uses_clean_classification_when_industry_label_has_controls(industry_store):
    session = api.SessionLocal()
    stock = session.query(Stock).filter_by(code="sh600000").one()
    stock.industry = "银行\n伪造标签"
    stock.industry_classification = "金融"
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)

    financial = next(row for row in result["items"] if row["industry"] == "金融")
    assert financial["source_field"] == "industry_classification"
    assert financial["members"] == 1
    assert all(row["industry"] != "银行\\n伪造标签" for row in result["items"])

@pytest.mark.parametrize("control", ["\u202e", "\u2066", "\u2069"])
def test_industry_heat_rejects_bidi_controls_in_industry_labels(industry_store, control):
    session = api.SessionLocal()
    stock = session.query(Stock).filter_by(code="sh600000").one()
    stock.industry = f"银行{control}伪造"
    stock.industry_classification = "金融"
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)

    financial = next(row for row in result["items"] if row["industry"] == "金融")
    assert financial["source_field"] == "industry_classification"
    assert financial["members"] == 1
    assert all(control not in row["industry"] for row in result["items"])



def test_industry_heat_excludes_derived_return_without_valid_previous_close(industry_store):
    session = api.SessionLocal()
    bar = session.query(DailyBar).filter_by(code="sh600000").one()
    bar.pct_chg = None
    bar.preclose = None
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"}, limit=30)

    bank = next(row for row in result["items"] if row["industry"] == "银行")
    assert bank["members"] == 1
    assert bank["constituents"][0]["code"] == "sh600001"
    assert result["coverage"]["unverified_or_unclassified"] == 1
