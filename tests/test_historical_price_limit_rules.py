from datetime import date
from decimal import Decimal

import pytest

from ashare.data.historical_price_limit_rules import (
    calculate_daily_limits, limit_rate, ipo_no_limit_sessions,
    ipo_special_limit_sessions,
)


def test_main_board_standard_and_st_rates():
    assert limit_rate("sh600000", date(2026, 12, 18), is_st=False) == Decimal("0.10")
    assert limit_rate("sh600000", date(2026, 12, 18), is_st=True) == Decimal("0.05")


def test_chinext_historical_rule_transition():
    assert limit_rate("sz300001", date(2020, 8, 21), is_st=False) == Decimal("0.10")
    assert limit_rate("sz300001", date(2020, 8, 24), is_st=False) == Decimal("0.20")
    assert limit_rate("sz300001", date(2020, 8, 21), is_st=True) == Decimal("0.05")
    assert limit_rate("sz300001", date(2020, 8, 24), is_st=True) == Decimal("0.20")


def test_chinext_legacy_delisting_transition_exceptions_remain_ten_percent():
    for code in ("sz300216", "sz300156", "sz300090"):
        assert limit_rate(code, date(2020, 8, 24), is_st=False) == Decimal("0.10")


def test_star_market_standard_rate():
    assert limit_rate("sh688001", date(2026, 12, 18), is_st=False) == Decimal("0.20")


def test_price_rounds_to_exchange_cent():
    upper, lower = calculate_daily_limits("sh600000", date(2026, 12, 18), "10.05", is_st=False)
    assert upper == Decimal("11.06")
    assert lower == Decimal("9.05")


def test_unsupported_board_is_not_guessed():
    assert limit_rate("sz400001", date(2026, 12, 18), is_st=False) is None
    assert calculate_daily_limits("sz400001", date(2026, 12, 18), "10", is_st=False) is None


@pytest.mark.parametrize("preclose", ["0", "-1", "NaN", "Infinity", "bad"])
def test_invalid_previous_close_rejected(preclose):
    with pytest.raises(ValueError):
        calculate_daily_limits("sh600000", date(2026, 12, 18), preclose, is_st=False)



def test_legacy_main_board_and_chinext_ipo_first_session_is_marked_special():
    assert ipo_special_limit_sessions("sh600000", date(2010, 1, 1)) == 1
    assert ipo_special_limit_sessions("sz300001", date(2010, 1, 1)) == 1
    assert ipo_special_limit_sessions("sh688001", date(2019, 7, 22)) == 0
    assert ipo_special_limit_sessions("sz300999", date(2020, 8, 24)) == 0


def test_ipo_no_limit_window_uses_board_reform_dates():
    assert ipo_no_limit_sessions("sh688001", date(2019, 7, 22)) == 5
    assert ipo_no_limit_sessions("sz300999", date(2020, 8, 24)) == 5
    assert ipo_no_limit_sessions("sh601999", date(2023, 4, 10)) == 5
    assert ipo_no_limit_sessions("sh600000", date(2010, 1, 1)) == 0
    assert ipo_no_limit_sessions("sz300001", date(2010, 1, 1)) == 0
