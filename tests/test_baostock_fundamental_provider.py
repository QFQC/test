from datetime import date

import pytest

from ashare.data.baostock_fundamental_provider import (
    BaostockFinancialIndicatorProvider,
    SOURCE,
)


class FakeResult:
    error_code = "0"
    error_msg = ""

    def __init__(self, row):
        self.fields = list(row)
        self.row = list(row.values())
        self.position = 0

    def next(self):
        if self.position:
            return False
        self.position = 1
        return True

    def get_row_data(self):
        return self.row


class FakeBaostock:
    def query_profit_data(self, **kwargs):
        return FakeResult({
            "code": "sh.600000", "pubDate": "2026-04-30", "statDate": "2026-03-31",
            "roeAvg": "0.074", "gpMargin": "0.32", "epsTTM": "0.8",
            "MBRevenue": "1200000000", "netProfit": "210000000",
        })

    def query_growth_data(self, **kwargs):
        return FakeResult({
            "code": "sh.600000", "pubDate": "2026-04-30", "statDate": "2026-03-31",
            "YOYPNI": "0.125",
        })

    def query_balance_data(self, **kwargs):
        return FakeResult({
            "code": "sh.600000", "pubDate": "2026-04-30", "statDate": "2026-03-31",
            "liabilityToAsset": "0.88", "currentRatio": "1.1", "quickRatio": "0.9",
        })

    def query_cash_flow_data(self, **kwargs):
        return FakeResult({
            "code": "sh.600000", "pubDate": "2026-04-30", "statDate": "2026-03-31",
            "CFOToOR": "0.06",
        })


def test_baostock_provider_maps_free_quarterly_fundamentals_and_publication_date():
    provider = BaostockFinancialIndicatorProvider(client=FakeBaostock())
    rows = provider.fetch_stock("600000", date(2026, 4, 1), date(2026, 12, 31))

    assert len(rows) == 1
    row = rows[0]
    assert row["code"] == "sh600000"
    assert row["report_period"] == date(2026, 3, 31)
    assert row["ann_date"] == date(2026, 4, 30)
    assert row["source"] == SOURCE
    assert row["roe"] == 7.4
    assert row["gross_margin"] == 32.0
    assert row["profit_growth"] == 12.5
    assert row["debt_to_assets"] == 88.0
    assert row["current_ratio"] == 1.1
    assert row["operating_cashflow_to_revenue"] == 0.06



def test_baostock_financial_provider_rejects_unsupported_exchange():
    import pytest
    from ashare.data.baostock_fundamental_provider import _baostock_code

    with pytest.raises(ValueError, match="仅支持沪深"):
        _baostock_code("bj430047")



class EmptyResult:
    error_code = "0"
    error_msg = ""
    fields = []

    def next(self):
        return False


class FakeQuarterlyBaostock:
    def _result(self, code, year, quarter, values):
        if quarter != 1:
            return EmptyResult()
        row = {
            "code": code,
            "pubDate": f"{year}-04-30",
            "statDate": f"{year}-03-31",
            **values,
        }
        return FakeResult(row)

    def query_profit_data(self, code, year, quarter):
        revenue = 100.0 if year == 2025 else 120.0
        return self._result(code, year, quarter, {
            "roeAvg": "0.08", "gpMargin": "0.30", "epsTTM": "1.0",
            "MBRevenue": str(revenue), "netProfit": "10",
        })

    def query_growth_data(self, code, year, quarter):
        return self._result(code, year, quarter, {"YOYPNI": "0.10"})

    def query_balance_data(self, code, year, quarter):
        return self._result(code, year, quarter, {
            "liabilityToAsset": "0.50", "currentRatio": "1.2", "quickRatio": "0.9",
        })

    def query_cash_flow_data(self, code, year, quarter):
        return self._result(code, year, quarter, {"CFOToOR": "0.08"})


def test_revenue_growth_uses_same_period_prior_year_revenue():
    provider = BaostockFinancialIndicatorProvider(client=FakeQuarterlyBaostock())
    rows = provider.fetch_stock("sh600000", date(2025, 1, 1), date(2026, 12, 31))

    current = next(row for row in rows if row["report_period"] == date(2026, 3, 31))
    assert current["revenue_growth"] == 20.0


def test_numeric_beijing_92_series_code_is_not_misclassified_as_shanghai():
    from ashare.data.baostock_fundamental_provider import _internal_code, _baostock_code

    assert _internal_code("920002") == "bj920002"
    with pytest.raises(ValueError, match="仅支持沪深"):
        _baostock_code("920002")
