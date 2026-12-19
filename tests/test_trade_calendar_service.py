"""Validation tests for trade-calendar market identifiers."""

import pytest

from ashare.data.trade_calendar_service import _normalize_market, _normalize_calendar_records


@pytest.mark.parametrize("market,expected", [("CN", "cn"), (" sh ", "sh"), ("HK", "hk")])
def test_normalize_market_trims_and_lowercases(market, expected):
    assert _normalize_market(market) == expected


@pytest.mark.parametrize("market", ["", "   ", "12345678901", None, 7])
def test_normalize_market_rejects_invalid_values(market):
    with pytest.raises(ValueError, match="市场标识"):
        _normalize_market(market)


def test_calendar_record_normalization_rejects_invalid_market_before_writing():
    with pytest.raises(ValueError, match="市场标识"):
        _normalize_calendar_records(
            [{"trade_date": "2026-12-18", "is_open": 1}],
            market="x" * 11,
        )



def test_trade_calendar_sync_upserts_existing_market_date():
    from datetime import date

    from ashare.data.trade_calendar_service import sync_trade_calendar
    from ashare.database import SessionLocal, TradeCalendar

    records = [{"trade_date": date(2026, 12, 18), "is_open": True}]
    first = sync_trade_calendar(records, market="CN", source="baostock")
    second = sync_trade_calendar(
        [{"trade_date": date(2026, 12, 18), "is_open": False}],
        market="CN", source="manual",
    )
    assert first["processed"] == second["processed"] == 1
    with SessionLocal() as session:
        row = session.query(TradeCalendar).filter_by(
            market="cn", trade_date=date(2026, 12, 18),
        ).one()
        assert row.is_open is False
        assert row.source == "manual"
