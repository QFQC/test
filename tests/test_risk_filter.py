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
