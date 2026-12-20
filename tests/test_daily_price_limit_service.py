from datetime import date
from decimal import Decimal
import pytest
from ashare.data.daily_price_limit_service import get_daily_price_limit, save_daily_price_limits

def record(**changes):
    row = {"code":"sh600000","trade_date":date(2026,12,18),"source":"exchange_vendor","upper_limit":"11.00","lower_limit":"9.00","security_status":"active"}
    row.update(changes)
    return row

def test_limits_upsert_and_read():
    save_daily_price_limits([record()])
    save_daily_price_limits([record(upper_limit="11.20")])
    row = get_daily_price_limit("sh600000",date(2026,12,18),source="exchange_vendor")
    assert Decimal(row["upper_limit"]) == Decimal("11.2000")

@pytest.mark.parametrize("changes", [{"source":"unknown"},{"upper_limit":"NaN"},{"lower_limit":"0"},{"upper_limit":"8","lower_limit":"9"},{"security_status":"bad"},{"trade_date":"2026-12-18"}])
def test_invalid_limit_rows_rejected(changes):
    with pytest.raises(ValueError):
        save_daily_price_limits([record(**changes)])

def test_duplicate_identity_rejected():
    with pytest.raises(ValueError,match="重复"):
        save_daily_price_limits([record(),record()])



def test_explicit_no_limit_status_can_be_persisted():
    save_daily_price_limits([record(
        source="baostock_rule_v1",
        upper_limit="10.0000",
        lower_limit="10.0000",
        security_status="no_limit",
    )])
    row = get_daily_price_limit(
        "sh600000", date(2026, 12, 18), source="baostock_rule_v1",
    )
    assert row["security_status"] == "no_limit"
    assert row["upper_limit"] == "10.0000"
    assert row["lower_limit"] == "10.0000"
