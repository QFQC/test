import numpy as np
import pandas as pd

from ashare.strategies.risk_filter import check_tradeability


def test_risk_filter_falls_back_to_risk_warning_when_is_st_is_missing():
    row = pd.Series({
        "listing_status": "listed",
        "is_st": np.nan,
        "risk_warning": True,
    })
    result = check_tradeability(row)
    assert result["eligible"] is False
    assert "风险警示股票" in result["reasons"]
    assert result["checks"]["risk_warning"] is True


def test_risk_filter_falls_back_to_paused_when_tradestatus_is_missing():
    row = pd.Series({
        "listing_status": "listed",
        "tradestatus": np.nan,
        "paused": True,
    })
    result = check_tradeability(row)
    assert result["eligible"] is False
    assert "停牌" in result["reasons"]
    assert result["checks"]["trading_status"] is True


def test_risk_filter_marks_missing_fields_as_unchecked():
    row = pd.Series({
        "listing_status": pd.NA,
        "is_st": pd.NA,
        "risk_warning": np.nan,
        "tradestatus": np.nan,
        "paused": np.nan,
        "is_trading": pd.NA,
        "upper_limit": np.inf,
        "lower_limit": np.nan,
        "close": np.nan,
        "listing_date": pd.NaT,
    })
    result = check_tradeability(row, signal_date="2026-12-16")
    assert result["checks"]["listing_status"] is False
    assert result["checks"]["risk_warning"] is False
    assert result["checks"]["trading_status"] is False
    assert result["eligible"] is False
    assert "缺少有效点时 ST/风险警示状态数据" in result["reasons"]
    assert "缺少有效交易状态数据" in result["reasons"]
    assert result["checks"]["upper_limit"] is False
    assert result["checks"]["lower_limit"] is False
    assert result["checks"]["listing_age"] is False


def test_risk_filter_does_not_reinclude_rejected_rows_with_duplicate_indexes():
    from ashare.strategies.risk_filter import filter_tradeable_stocks

    data = pd.DataFrame(
        [
            {
                "code": "sh600000",
                "listing_status": "listed",
                "is_st": False,
                "tradestatus": 1,
            },
            {
                "code": "sh600001",
                "listing_status": "listed",
                "is_st": True,
                "tradestatus": 1,
            },
        ],
        index=[7, 7],
    )

    accepted, rejected = filter_tradeable_stocks(data)

    assert accepted["code"].tolist() == ["sh600000"]
    assert [item["code"] for item in rejected] == ["sh600001"]


import pytest


@pytest.mark.parametrize("value", [True, False, -1, 1.5, float("nan"), float("inf"), "60"])
def test_risk_filter_rejects_invalid_min_listing_days(value):
    row = pd.Series({"is_st": False, "tradestatus": 1})
    with pytest.raises(ValueError, match="min_listing_days"):
        check_tradeability(row, min_listing_days=value)


def test_batch_risk_filter_rejects_invalid_min_listing_days():
    from ashare.strategies.risk_filter import filter_tradeable_stocks

    data = pd.DataFrame([{"code": "sh600000", "is_st": False, "tradestatus": 1}])
    with pytest.raises(ValueError, match="min_listing_days"):
        filter_tradeable_stocks(data, min_listing_days=float("nan"))


@pytest.mark.parametrize("bad_status", [True, False, np.bool_(True), np.bool_(False)])
def test_risk_filter_rejects_boolean_tradestatus_even_with_fallback_fields(bad_status):
    row = pd.Series({
        "listing_status": "listed",
        "is_st": False,
        "tradestatus": bad_status,
        "paused": False,
    })
    result = check_tradeability(row)
    assert result["eligible"] is False
    assert "交易状态值无效" in result["reasons"]
    assert result["checks"]["trading_status"] is False


def test_risk_filter_does_not_coerce_boolean_limit_prices_to_numeric_values():
    row = pd.Series({
        "listing_status": "listed",
        "is_st": False,
        "tradestatus": 1,
        "close": 10.0,
        "upper_limit": np.bool_(True),
        "lower_limit": np.bool_(False),
    })
    result = check_tradeability(row)
    assert result["checks"]["upper_limit"] is False
    assert result["checks"]["lower_limit"] is False
    assert "收盘价触及涨停价" not in result["reasons"]
    assert "收盘价触及跌停价" not in result["reasons"]
