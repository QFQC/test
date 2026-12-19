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


def test_tushare_import_uses_unadjusted_bar_for_security_status_and_fails_closed():
    from ashare.data.tushare_price_limit_provider import fetch_and_store_daily_price_limits
    from ashare.database import (
        DailyBar, DailyPriceLimit, SessionLocal, Stock,
    )

    day = date(2026, 12, 18)
    with SessionLocal() as session, session.begin():
        session.add_all([
            Stock(code="sh600000", name="浦发银行", market="sh", listing_status="listed", source="test"),
            Stock(code="sz000001", name="平安银行", market="sz", listing_status="listed", source="test"),
        ])
        session.add(DailyBar(
            code="sh600000", trade_date=day,
            open=10, high=10, low=10, close=10, volume=1000, amount=10000,
            tradestatus=1, source="verified_bars", adjust_type="none",
            quality_status="passed",
        ))

    class Provider:
        source = "tushare_stk_limit"

        def fetch_trade_date(self, requested_day):
            assert requested_day == day
            return [
                {"code": "sh600000", "trade_date": day, "source": self.source,
                 "upper_limit": Decimal("11"), "lower_limit": Decimal("9")},
                {"code": "sz000001", "trade_date": day, "source": self.source,
                 "upper_limit": Decimal("11"), "lower_limit": Decimal("9")},
            ]

    result = fetch_and_store_daily_price_limits(
        day, bar_source="verified_bars", provider=Provider(),
    )
    assert result["saved"] == 2
    assert result["unknown_status"] == 1

    with SessionLocal() as session:
        active = session.get(DailyPriceLimit, ("sh600000", day, "tushare_stk_limit"))
        unknown = session.get(DailyPriceLimit, ("sz000001", day, "tushare_stk_limit"))
        assert active.security_status == "active"
        assert unknown.security_status == "unknown"



def test_price_limit_refresh_populates_unadjusted_baostock_bars_for_paper_matching():
    from ashare.data.tushare_price_limit_provider import fetch_and_store_daily_price_limits
    from ashare.database import DailyBar, DailyPriceLimit, SessionLocal, Stock

    day = date(2026, 12, 18)
    with SessionLocal() as session, session.begin():
        session.add(Stock(
            code="sh600000", name="浦发银行", market="sh",
            listing_status="listed", source="test",
        ))

    class LimitProvider:
        source = "tushare_stk_limit"

        def fetch_trade_date(self, requested_day):
            assert requested_day == day
            return [{
                "code": "sh600000", "trade_date": day,
                "source": self.source,
                "upper_limit": Decimal("11"), "lower_limit": Decimal("9"),
            }]

    class BarsProvider:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_daily_market_snapshot(self, requested_day):
            assert requested_day == day
            return pd.DataFrame([{
                "code": "sh600000", "trade_date": day,
                "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
                "volume": 100000.0, "amount": 1020000.0, "preclose": 10.0,
                "turn": 1.2, "tradestatus": 1, "pct_chg": 2.0,
                "pe_ttm": 10.0, "pb_mrq": 1.0, "ps_ttm": 1.2,
                "pcf_ncf_ttm": 2.0, "is_st": 0,
                "source": "baostock", "adjust_type": "none",
            }])

    result = fetch_and_store_daily_price_limits(
        day, bar_source="baostock",
        provider=LimitProvider(), bar_provider=BarsProvider(),
    )
    assert result["unknown_status"] == 0
    with SessionLocal() as session:
        bar = session.query(DailyBar).filter_by(
            code="sh600000", trade_date=day,
            source="baostock", adjust_type="none",
        ).one()
        limit = session.get(DailyPriceLimit, ("sh600000", day, "tushare_stk_limit"))
        assert bar.quality_status == "passed"
        assert bar.tradestatus == 1
        assert limit.security_status == "active"
