from datetime import date

import pandas as pd
import pytest

from ashare.backtest.engine import _filter_listing_lifecycle
from ashare.backtest.models import BacktestError


def test_backtest_bars_are_limited_to_listing_lifecycle():
    frame = pd.DataFrame([
        {"code": "sh600000", "trade_date": pd.Timestamp("1999-11-09"), "close": 9.0},
        {"code": "sh600000", "trade_date": pd.Timestamp("1999-11-10"), "close": 10.0},
        {"code": "sh600000", "trade_date": pd.Timestamp("2024-01-02"), "close": 11.0},
        {"code": "sh600000", "trade_date": pd.Timestamp("2024-01-03"), "close": 12.0},
    ])
    metadata = {"sh600000": {"listing_date": "1999-11-10", "delisting_date": "2024-01-02"}}
    result = _filter_listing_lifecycle(frame, metadata)
    assert result["trade_date"].dt.date.tolist() == [date(1999, 11, 10), date(2024, 1, 2)]
    assert result["close"].tolist() == [10.0, 11.0]


def test_backtest_lifecycle_filter_allows_missing_delisting_date_for_listed_security():
    frame = pd.DataFrame([
        {"code": "sh600001", "trade_date": pd.Timestamp("2020-01-02"), "close": 10.0},
    ])
    metadata = {"sh600001": {"listing_date": "1999-11-10", "delisting_date": None}}
    assert _filter_listing_lifecycle(frame, metadata).equals(frame)


def test_backtest_lifecycle_filter_rejects_missing_listing_date():
    frame = pd.DataFrame([
        {"code": "sh600001", "trade_date": pd.Timestamp("2020-01-02"), "close": 10.0},
    ])
    metadata = {"sh600001": {"listing_date": None, "delisting_date": None}}
    with pytest.raises(BacktestError, match="缺少 listing_date"):
        _filter_listing_lifecycle(frame, metadata)


def test_backtest_lifecycle_filter_rejects_missing_security_master_record():
    frame = pd.DataFrame([
        {"code": "sh600001", "trade_date": pd.Timestamp("2020-01-02"), "close": 10.0},
    ])
    with pytest.raises(BacktestError, match="证券主数据缺失"):
        _filter_listing_lifecycle(frame, {})


def test_backtest_lifecycle_filter_rejects_malformed_master_date():
    frame = pd.DataFrame([
        {"code": "sh600000", "trade_date": pd.Timestamp("2020-01-02"), "close": 10.0},
    ])
    with pytest.raises(BacktestError, match="listing_date 无效"):
        _filter_listing_lifecycle(frame, {"sh600000": {"listing_date": "not-a-date"}})
