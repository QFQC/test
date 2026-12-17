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



def test_quality_rejects_null_identifiers_including_pandas_nan():
    frame = pd.DataFrame([
        {**_row(), "code": float("nan")},
        {**_row(), "source": None},
        {**_row(), "adjust_type": float("nan")},
    ])

    result = check_daily_bars(frame, persist=False)

    assert result["failed"] == 3
    assert all(item["quality_status"] == "failed" for item in result["results"])
    assert "股票代码为空" in result["results"][0]["issues"]
    assert "数据源为空" in result["results"][1]["issues"]
    assert "复权类型为空" in result["results"][2]["issues"]



def test_duplicate_identity_is_reported_separately_from_required_fields():
    import json

    from ashare.database import DataQuality, SessionLocal

    frame = pd.DataFrame([_row(), _row()])
    session = SessionLocal()
    try:
        with session.begin():
            result = check_daily_bars(frame, session=session)

        records = session.query(DataQuality).order_by(DataQuality.id).all()
        assert result["failed"] == 2
        assert len(records) == 2
        for record in records:
            checks = json.loads(record.checks_json)
            assert checks["duplicate_identity"] is False
            assert checks["required_fields"] is True
    finally:
        session.close()



def test_quality_rejects_malformed_trade_date_suffix_instead_of_truncating():
    frame = pd.DataFrame([
        {**_row(), "trade_date": "2026-12-16garbage"},
        {**_row(), "trade_date": "2026-12-16 12:30:00 trailing"},
        {**_row(), "trade_date": "not-a-date"},
    ])

    result = check_daily_bars(frame, persist=False)

    assert result["total"] == 3
    assert result["failed"] == 3
    assert all(item["trade_date"] is None for item in result["results"])
    assert all("交易日期格式无效" in item["issues"] for item in result["results"])


def test_quality_accepts_complete_iso_date_and_timestamp_strings():
    frame = pd.DataFrame([
        {**_row(), "trade_date": "2026-12-16"},
        {**_row(), "trade_date": "2026-12-16T15:00:00"},
    ])

    result = check_daily_bars(frame, persist=False)

    assert result["total"] == 2
    assert result["failed"] == 2
    assert all(item["trade_date"] == date(2026, 12, 16) for item in result["results"])
    assert all(
        "股票代码与交易日期存在重复记录" in item["issues"]
        for item in result["results"]
    )
