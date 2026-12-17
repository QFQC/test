from datetime import date

import pandas as pd

from ashare.data.data_quality_service import check_daily_bars


def _row(adjust_type="qfq", source="baostock"):
    return {
        "code": "sh600000",
        "trade_date": date(2026, 12, 16),
        "open": 10.0,
        "high": 10.5,
        "low": 9.8,
        "close": 10.2,
        "volume": 10000,
        "amount": 102000,
        "source": source,
        "adjust_type": adjust_type,
    }


def test_quality_duplicate_identity_includes_source_and_adjust_type():
    frame = pd.DataFrame([
        _row(adjust_type="qfq"),
        _row(adjust_type="hfq"),
        _row(source="another_source", adjust_type="qfq"),
    ])
    result = check_daily_bars(frame, persist=False)
    assert result["total"] == 3
    assert result["passed"] == 3
    assert result["failed"] == 0


def test_quality_flags_duplicate_same_composite_identity():
    frame = pd.DataFrame([
        _row(adjust_type="qfq"),
        _row(adjust_type="qfq"),
    ])
    result = check_daily_bars(frame, persist=False)
    assert result["total"] == 2
    assert result["passed"] == 0
    assert result["failed"] == 2
    assert all(
        "股票代码与交易日期存在重复记录" in row["issues"]
        for row in result["results"]
    )
