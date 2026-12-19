import pandas as pd
import pytest

from ashare.data.stock_service import _prepare_stock_records


def _basic_row(*, status=1, ipo_date="2000-01-01", out_date=""):
    return pd.DataFrame([{
        "code": "sh.600000",
        "code_name": "浦发银行",
        "ipoDate": ipo_date,
        "outDate": out_date,
        "type": 1,
        "status": status,
    }])


def test_prepare_stock_records_accepts_consistent_active_lifecycle():
    records = _prepare_stock_records(_basic_row())

    assert records[0]["listing_date"].isoformat() == "2000-01-01"
    assert records[0]["delisting_date"] is None
    assert records[0]["listing_status"] == "listed"


def test_prepare_stock_records_accepts_consistent_delisted_lifecycle():
    records = _prepare_stock_records(
        _basic_row(status=0, out_date="2024-06-28")
    )

    assert records[0]["delisting_date"].isoformat() == "2024-06-28"
    assert records[0]["listing_status"] == "delisted"


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (_basic_row(ipo_date=""), "ipoDate 缺失"),
        (_basic_row(status=0), "已退市股票缺少 outDate"),
        (
            _basic_row(status=1, out_date="2024-06-28"),
            "状态与退市日期冲突",
        ),
        (
            _basic_row(status=0, ipo_date="2024-07-01", out_date="2024-06-28"),
            "outDate 早于 ipoDate",
        ),
    ],
)
def test_prepare_stock_records_rejects_inconsistent_lifecycle(row, message):
    with pytest.raises(ValueError, match=message):
        _prepare_stock_records(row)
