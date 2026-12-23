from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, DataQuality, DailyBar, DailyPriceLimit, Stock
from ashare.data import market_breadth_api as api


@pytest.fixture
def breadth_store(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        Stock.__table__, DailyBar.__table__, DataQuality.__table__,
        DailyPriceLimit.__table__,
    ])
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "SessionLocal", factory)
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 0, 30))
    session = factory()
    session.add_all([
        Stock(code="sh600000", name="A", market="SH", listing_status="listed"),
        Stock(code="sh600001", name="B", market="SH", listing_status="listed"),
        Stock(code="sh600002", name="C", market="SH", listing_status="listed"),
    ])
    for code, close, pct, status in [
        ("sh600000", 11.0, 1.0, 1),
        ("sh600001", 9.0, -1.0, 1),
        ("sh600002", 10.0, 0.0, 1),
    ]:
        session.add(DailyBar(
            code=code, trade_date=date(2026, 12, 21), open=10, high=11,
            low=9, close=close, volume=100, amount=1000, preclose=10,
            pct_chg=pct, tradestatus=status, source="baostock",
            adjust_type="none", quality_status="passed",
        ))
        session.add(DataQuality(
            code=code, trade_date=date(2026, 12, 21), source="baostock",
            adjust_type="none", quality_status="passed",
            checked_at=datetime(2026, 12, 22),
        ))
    session.add_all([
        DailyPriceLimit(code="sh600000", trade_date=date(2026, 12, 21),
                        source="exchange-a", upper_limit=Decimal("11"),
                        lower_limit=Decimal("9"), security_status="active"),
        DailyPriceLimit(code="sh600001", trade_date=date(2026, 12, 21),
                        source="exchange-a", upper_limit=Decimal("11"),
                        lower_limit=Decimal("9"), security_status="active"),
    ])
    session.commit()
    session.close()
    yield engine
    engine.dispose()


def _endpoint():
    router = api.build_router(lambda: {"id": "reader"})
    return next(route.endpoint for route in router.routes
                if route.path == "/api/v1/market/breadth")


def test_breadth_counts_advances_declines_and_unchanged(breadth_store):
    result = _endpoint()(user={"id": "reader"})
    assert result["trade_date"] == "2026-12-21"
    assert result["counts"]["advancing"] == 1
    assert result["counts"]["declining"] == 1
    assert result["counts"]["unchanged"] == 1
    assert result["coverage"]["quality_approved"] == 3


def test_breadth_fails_closed_for_any_failed_quality_record(breadth_store):
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 0, 1),
    ))
    session.commit()
    session.close()
    result = _endpoint()(user={"id": "reader"})
    assert result["counts"]["unverified"] == 1
    assert result["counts"]["advancing"] == 0


def test_breadth_hides_price_limit_counts_when_any_approved_security_lacks_evidence(breadth_store):
    result = _endpoint()(user={"id": "reader"})
    assert result["counts"]["limit_up"] is None
    assert result["counts"]["limit_down"] is None
    assert result["coverage"]["price_limit_verified"] == 2
    assert result["coverage"]["price_limit_coverage_complete"] is False


def test_breadth_reports_price_limit_counts_only_with_complete_unique_evidence(breadth_store):
    session = api.SessionLocal()
    session.add(DailyPriceLimit(
        code="sh600002", trade_date=date(2026, 12, 21), source="exchange-a",
        upper_limit=Decimal("11"), lower_limit=Decimal("9"), security_status="active",
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})

    assert result["counts"]["limit_up"] == 1
    assert result["counts"]["limit_down"] == 1
    assert result["coverage"]["price_limit_coverage_complete"] is True



def test_breadth_exposes_activity_only_for_quality_approved_cohort(breadth_store):
    result = _endpoint()(user={"id": "reader"})
    assert result["activity"]["status"] == "available"
    assert result["activity"]["amount_total"] == "3000.0"
    assert result["activity"]["volume_total"] == "300.0"
    assert result["activity"]["source"] == "baostock"
    assert result["coverage"]["activity_approved"] == 3


def test_breadth_activity_fails_closed_for_invalid_amount(breadth_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update(
        {DailyBar.amount: -1}
    )
    session.commit()
    session.close()
    result = _endpoint()(user={"id": "reader"})
    assert result["activity"]["status"] == "unavailable"
    assert result["activity"]["amount_total"] is None
    assert result["activity"]["volume_total"] is None



def test_breadth_does_not_count_missing_pct_with_invalid_preclose_as_unchanged(breadth_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        DailyBar.pct_chg: None,
        DailyBar.preclose: 0,
    })
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})

    assert result["counts"]["unverified"] == 1
    assert result["counts"]["unchanged"] == 1
    assert result["coverage"]["quality_approved"] == 2


def test_breadth_activity_fails_closed_for_non_finite_values(breadth_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        DailyBar.amount: float("inf"),
    })
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})

    assert result["activity"]["status"] == "unavailable"
    assert result["activity"]["amount_total"] is None
    assert result["activity"]["volume_total"] is None



def test_breadth_marks_listed_securities_without_daily_bars_unverified_and_disables_activity(breadth_store):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600002").delete()
    session.query(DataQuality).filter(DataQuality.code == "sh600002").delete()
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})

    assert result["coverage"]["listed_universe"] == 3
    assert result["coverage"]["bars_on_date"] == 2
    assert result["coverage"]["missing_bars"] == 1
    assert result["counts"]["unverified"] == 1
    assert result["activity"]["status"] == "unavailable"
    assert result["activity"]["amount_total"] is None



def test_breadth_hides_price_limit_counts_when_provider_records_are_ambiguous(breadth_store):
    session = api.SessionLocal()
    session.add(DailyPriceLimit(
        code="sh600000", trade_date=date(2026, 12, 21), source="exchange-b",
        upper_limit=Decimal("12"), lower_limit=Decimal("8"), security_status="active",
    ))
    session.add(DailyPriceLimit(
        code="sh600002", trade_date=date(2026, 12, 21), source="exchange-a",
        upper_limit=Decimal("11"), lower_limit=Decimal("9"), security_status="active",
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})

    assert result["counts"]["limit_up"] is None
    assert result["counts"]["limit_down"] is None
    assert result["coverage"]["price_limit_coverage_complete"] is False


def test_breadth_uses_latest_quality_check_after_historical_failure(breadth_store, monkeypatch):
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

    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 2, 0))
    result = _endpoint()(user={"id": "reader"})
    assert result["counts"]["unverified"] == 0
    assert result["counts"]["advancing"] >= 1


def test_breadth_ignores_future_dated_bars_when_selecting_snapshot_date(breadth_store):
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sh600000", trade_date=date(2026, 12, 23),
        open=10, high=11, low=9, close=10.5, volume=100,
        amount=1000, preclose=10, pct_chg=5, tradestatus=1,
        source="baostock", adjust_type="none", quality_status="passed",
    ))
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 23), source="baostock",
        adjust_type="none", quality_status="passed",
        checked_at=datetime(2026, 12, 22, 1, 0),
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    assert result["trade_date"] == "2026-12-21"
    assert result["coverage"]["bars_on_date"] == 3



def test_breadth_excludes_security_with_multiple_same_day_provider_bars(breadth_store):
    session = api.SessionLocal()
    session.add(DailyBar(
        code="sh600000", trade_date=date(2026, 12, 21), open=10, high=12,
        low=9, close=11, volume=100, amount=1000, preclose=10,
        pct_chg=10, source="other-provider", adjust_type="none",
        quality_status="passed", tradestatus=1,
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})
    assert result["coverage"]["ambiguous_bars"] == 1
    assert result["coverage"]["quality_approved"] == 2
    assert result["counts"]["unverified"] == 1
    assert result["counts"]["limit_up"] is None
    assert result["activity"]["status"] == "unavailable"
    assert result["activity"]["amount_total"] is None
    assert result["activity"]["volume_total"] is None
    assert result["activity"]["status"] == "unavailable"
    assert result["activity"]["amount_total"] is None
    assert result["activity"]["volume_total"] is None


def test_breadth_activity_fails_closed_when_decimal_aggregate_overflows(breadth_store):
    from decimal import Overflow, localcontext

    session = api.SessionLocal()
    session.query(DailyBar).update({DailyBar.amount: 1_000_000_000})
    session.commit()
    session.close()

    with localcontext() as context:
        context.Emax = 8
        context.traps[Overflow] = True
        result = _endpoint()(user={"id": "reader"})

    assert result["activity"]["status"] == "unavailable"
    assert result["activity"]["amount_total"] is None
    assert result["activity"]["volume_total"] is None


def test_breadth_marks_return_arithmetic_overflow_unverified(breadth_store):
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
        result = _endpoint()(user={"id": "reader"})

    assert result["counts"]["unverified"] == 1
    assert result["counts"]["advancing"] == 0
    assert result["counts"]["declining"] == 1
    assert result["counts"]["unchanged"] == 1


def test_breadth_ignores_quality_checks_after_fixed_request_cutoff(breadth_store, monkeypatch):
    monkeypatch.setattr(
        api, "now_shanghai_naive",
        lambda: datetime(2026, 12, 22, 0, 30),
    )
    session = api.SessionLocal()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed",
        checked_at=datetime(2026, 12, 22, 0, 31),
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})

    # A future failure must not rewrite what was knowable at request time.
    assert result["counts"]["unverified"] == 0
    assert result["counts"]["advancing"] == 1



@pytest.mark.parametrize("invalid_status", [2, -1])
def test_breadth_rejects_unsupported_trading_status_values(breadth_store, invalid_status):
    session = api.SessionLocal()
    session.query(DailyBar).filter(DailyBar.code == "sh600000").update({
        DailyBar.tradestatus: invalid_status,
    })
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})

    assert result["counts"]["unverified"] == 1
    assert result["counts"]["advancing"] == 0
    assert result["counts"]["suspended"] == 0
    assert result["coverage"]["quality_approved"] == 2
    assert result["activity"]["status"] == "unavailable"


def test_breadth_uses_highest_id_when_quality_checks_share_timestamp(breadth_store):
    session = api.SessionLocal()
    checked_at = datetime(2026, 12, 22, 0, 0)
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="passed", checked_at=checked_at,
    ))
    session.flush()
    session.add(DataQuality(
        code="sh600000", trade_date=date(2026, 12, 21), source="baostock",
        adjust_type="none", quality_status="failed", checked_at=checked_at,
    ))
    session.commit()
    session.close()

    result = _endpoint()(user={"id": "reader"})

    assert result["counts"]["unverified"] == 1
    assert result["counts"]["advancing"] == 0
    assert result["activity"]["status"] == "unavailable"
