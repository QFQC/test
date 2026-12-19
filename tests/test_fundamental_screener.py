from datetime import date

from fastapi.testclient import TestClient

import ashare.web as web
from ashare.database import DailyBar, FinancialStatementSnapshot, SessionLocal, Stock


API_KEY = "financial-screener-test-key-with-at-least-32-bytes"


def test_screener_joins_latest_public_financials_as_of_market_date(monkeypatch):
    market_date = date(2098, 12, 30)
    with SessionLocal() as session, session.begin():
        session.add_all([
            Stock(code="sh600000", name="浦发银行", market="sh", industry="银行"),
            Stock(code="sz000001", name="平安银行", market="sz", industry="银行"),
        ])
        session.add_all([
            DailyBar(
                code="sh600000", trade_date=market_date,
                open=10, high=10.5, low=9.9, close=10.2, volume=100000,
                amount=1020000, pct_chg=1.0, turn=0.5, pe_ttm=6, pb_mrq=0.6,
                source="baostock", adjust_type="qfq",
            ),
            DailyBar(
                code="sz000001", trade_date=market_date,
                open=11, high=11.5, low=10.9, close=11.2, volume=90000,
                amount=1008000, pct_chg=0.5, turn=0.4, pe_ttm=7, pb_mrq=0.7,
                source="baostock", adjust_type="qfq",
            ),
        ])
        session.add(FinancialStatementSnapshot(
            code="sh600000", report_period=date(2098, 9, 30),
            ann_date=date(2098, 10, 30), source="tushare_fina_indicator",
            roe=15.5, debt_to_assets=90.0, revenue_growth=12.0, profit_growth=18.0,
        ))
        # Same-day announcement is deliberately excluded from the 2098-12-30
        # signal because the source contains no announcement time.
        session.add(FinancialStatementSnapshot(
            code="sz000001", report_period=date(2098, 9, 30),
            ann_date=market_date, source="tushare_fina_indicator",
            roe=30.0, debt_to_assets=50.0, revenue_growth=20.0, profit_growth=22.0,
        ))

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    response = client.get(
        "/api/v1/screener?min_roe=10&min_revenue_growth=5",
        headers={"X-API-Key": API_KEY},
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["code"] for item in items] == ["sh600000"]
    assert items[0]["fundamental_report_period"] == "2098-09-30"
    assert items[0]["fundamental_ann_date"] == "2098-10-30"
    assert items[0]["roe"] == 15.5
    assert items[0]["revenue_growth"] == 12.0
    assert items[0]["profit_growth"] == 18.0
    assert items[0]["debt_to_assets"] == 90.0


def test_screener_keeps_missing_financial_fields_null(monkeypatch):
    market_date = date(2098, 12, 30)
    with SessionLocal() as session, session.begin():
        session.add(Stock(code="sh600001", name="测试银行", market="sh", industry="银行"))
        session.add(DailyBar(
            code="sh600001", trade_date=market_date,
            open=10, high=10.5, low=9.9, close=10.2, volume=100000,
            amount=1020000, pct_chg=1.0, turn=0.5,
            source="baostock", adjust_type="qfq",
        ))

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    response = client.get(
        "/api/v1/screener",
        headers={"X-API-Key": API_KEY},
    )

    assert response.status_code == 200
    item = next(row for row in response.json()["items"] if row["code"] == "sh600001")
    assert item["roe"] is None
    assert item["revenue_growth"] is None
    assert item["profit_growth"] is None
    assert item["debt_to_assets"] is None
