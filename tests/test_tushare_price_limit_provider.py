from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from ashare.data.tushare_price_limit_provider import (
    TusharePriceLimitProvider,
    _internal_code,
)


class FakeTushare:
    def __init__(self, frame):
        self.frame = frame
        self.calls = []

    def stk_limit(self, **kwargs):
        self.calls.append(kwargs)
        return self.frame


def test_tushare_price_limit_provider_normalizes_exchange_codes_and_prices():
    day = date(2026, 12, 18)
    fake = FakeTushare(pd.DataFrame([{
        "trade_date": "20261218",
        "ts_code": "600000.SH",
        "up_limit": 11.00,
        "down_limit": 9.00,
    }]))
    rows = TusharePriceLimitProvider(client=fake).fetch_trade_date(day)
    assert rows == [{
        "code": "sh600000",
        "trade_date": day,
        "source": "tushare_stk_limit",
        "upper_limit": Decimal("11.0000"),
        "lower_limit": Decimal("9.0000"),
    }]
    assert fake.calls == [{
        "trade_date": "20261218",
        "fields": "trade_date,ts_code,up_limit,down_limit",
    }]


@pytest.mark.parametrize("code", ["600000", "600000.XX", "ABC.SH", "60000.SH"])
def test_tushare_code_rejects_unknown_or_malformed_exchange_codes(code):
    with pytest.raises(ValueError):
        _internal_code(code)


def test_tushare_price_limit_provider_fails_closed_on_wrong_date_or_duplicate_codes():
    day = date(2026, 12, 18)
    wrong_day = FakeTushare(pd.DataFrame([{
        "trade_date": "20261217", "ts_code": "600000.SH",
        "up_limit": 11.0, "down_limit": 9.0,
    }]))
    with pytest.raises(ValueError, match="非请求日期"):
        TusharePriceLimitProvider(client=wrong_day).fetch_trade_date(day)

    duplicate = FakeTushare(pd.DataFrame([
        {"trade_date": "20261218", "ts_code": "600000.SH", "up_limit": 11.0, "down_limit": 9.0},
        {"trade_date": "20261218", "ts_code": "600000.SH", "up_limit": 11.0, "down_limit": 9.0},
    ]))
    with pytest.raises(ValueError, match="重复"):
        TusharePriceLimitProvider(client=duplicate).fetch_trade_date(day)
