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
