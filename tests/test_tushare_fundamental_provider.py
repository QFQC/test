from datetime import date

import pandas as pd
import pytest

from ashare.data.tushare_fundamental_provider import (
    SOURCE,
    TushareFinancialIndicatorProvider,
    get_fundamental_snapshot,
    upsert_financial_snapshots,
)


class FakeTushare:
    def __init__(self, frame):
        self.frame = frame
        self.kwargs = None

    def fina_indicator(self, **kwargs):
        self.kwargs = kwargs
        return self.frame.copy()


def _frame(**overrides):
    row = {
        "ts_code": "600000.SH",
        "ann_date": "20260430",
        "end_date": "20260331",
        "roe": 3.5,
        "debt_to_assets": 91.2,
        "or_yoy": 8.1,
        "netprofit_yoy": 12.2,
        "grossprofit_margin": 25.0,
        "current_ratio": 1.1,
        "quick_ratio": 0.9,
        "ocf_to_or": 0.08,
        "eps": 0.2,
        "bps": 12.5,
        "total_revenue": 1.2e9,
        "n_income_attr_p": 2.1e8,
        "total_assets": 8.5e10,
        "total_liab": 7.0e10,
    }
    row.update(overrides)
    return pd.DataFrame([row])


def test_provider_maps_tushare_financial_fields_and_dates():
    client = FakeTushare(_frame())
    provider = TushareFinancialIndicatorProvider(client=client)
    rows = provider.fetch_stock("sh600000", date(2026, 1, 1), date(2026, 12, 31))

    assert client.kwargs["ts_code"] == "600000.SH"
    assert rows[0]["code"] == "sh600000"
    assert rows[0]["report_period"] == date(2026, 3, 31)
    assert rows[0]["ann_date"] == date(2026, 4, 30)
    assert rows[0]["revenue_growth"] == 8.1
    assert rows[0]["profit_growth"] == 12.2
    assert rows[0]["debt_to_assets"] == 91.2
    assert rows[0]["source"] == SOURCE


def test_provider_rejects_announcement_date_outside_requested_range():
    provider = TushareFinancialIndicatorProvider(client=FakeTushare(_frame()))
    with pytest.raises(ValueError, match="超出请求范围"):
        provider.fetch_stock("600000", date(2026, 5, 1), date(2026, 12, 31))


def test_provider_rejects_invalid_returned_security_and_duplicate_reports():
    frame = _frame(ts_code="000001.SZ")
    provider = TushareFinancialIndicatorProvider(client=FakeTushare(frame))
    with pytest.raises(ValueError, match="非请求证券"):
        provider.fetch_stock("600000", date(2026, 1, 1), date(2026, 12, 31))

    duplicate = pd.concat([_frame(), _frame()], ignore_index=True)
    provider = TushareFinancialIndicatorProvider(client=FakeTushare(duplicate))
    with pytest.raises(ValueError, match="重复"):
        provider.fetch_stock("600000", date(2026, 1, 1), date(2026, 12, 31))


def test_snapshot_upsert_and_point_in_time_asof(monkeypatch):
    from ashare.database import Base, engine
    Base.metadata.create_all(engine)
    rows = [
        {
            "code": "sh600000",
            "report_period": date(2025, 9, 30),
            "ann_date": date(2025, 10, 30),
            "source": SOURCE,
            "roe": 7.2,
            "debt_to_assets": 88.0,
            "revenue_growth": 5.1,
            "profit_growth": 3.2,
            "gross_margin": 22.0,
            "current_ratio": 1.1,
            "quick_ratio": 0.8,
            "operating_cashflow_to_revenue": 0.05,
            "eps": 0.3,
            "bps": 10.0,
            "total_revenue": 1e9,
            "net_profit_parent": 1e8,
            "total_assets": 1e10,
            "total_liabilities": 8e9,
        },
        {
            "code": "sh600000",
            "report_period": date(2025, 12, 31),
            "ann_date": date(2026, 3, 28),
            "source": SOURCE,
            "roe": 8.4,
            "debt_to_assets": 87.0,
            "revenue_growth": 7.1,
            "profit_growth": 6.2,
            "gross_margin": 23.0,
            "current_ratio": 1.2,
            "quick_ratio": 0.9,
            "operating_cashflow_to_revenue": 0.06,
            "eps": 0.4,
            "bps": 10.5,
            "total_revenue": 1.2e9,
            "net_profit_parent": 1.2e8,
            "total_assets": 1.1e10,
            "total_liabilities": 8.5e9,
        },
        {
            # A later restatement of an older report must not displace a newer
            # report period that was already publicly available.
            "code": "sh600000",
            "report_period": date(2024, 12, 31),
            "ann_date": date(2026, 3, 27),
            "source": SOURCE,
            "roe": 99.0,
            "debt_to_assets": 1.0,
            "revenue_growth": 99.0,
            "profit_growth": 99.0,
            "gross_margin": 99.0,
            "current_ratio": 99.0,
            "quick_ratio": 99.0,
            "operating_cashflow_to_revenue": 99.0,
            "eps": 99.0,
            "bps": 99.0,
            "total_revenue": 99.0,
            "net_profit_parent": 99.0,
            "total_assets": 99.0,
            "total_liabilities": 99.0,
        },
    ]
    assert upsert_financial_snapshots(rows) == 3
    # A report announced on the query date is not assumed available before
    # that day's close; only the earlier public announcement is eligible.
    current = get_fundamental_snapshot("sh600000", date(2026, 3, 28))
    assert current["report_period"] == "2025-09-30"
    later = get_fundamental_snapshot("sh600000", date(2026, 3, 29))
    assert later["report_period"] == "2025-12-31"
