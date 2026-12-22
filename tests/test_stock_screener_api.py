from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, DataQuality, DailyBar, FinancialStatementSnapshot, Stock
from ashare.data.stock_screener_api import build_router


def test_screener_requires_passed_quality_and_strictly_prior_financial_announcement(monkeypatch):
    import ashare.data.stock_screener_api as screener_api

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        Stock.__table__, DailyBar.__table__, DataQuality.__table__,
        FinancialStatementSnapshot.__table__,
    ])
    factory = sessionmaker(bind=engine)
    session = factory()
    trade_date = date(2026, 12, 21)
    try:
        session.add_all([
            Stock(code="sh600000", name="浦发银行", market="sh", industry="银行",
                  listing_status="listed"),
            Stock(code="sz000001", name="平安银行", market="sz", industry="银行",
                  listing_status="listed"),
        ])
        for code in ("sh600000", "sz000001"):
            session.add(DailyBar(
                code=code, trade_date=trade_date, open=10, high=11, low=9,
                close=10.5, volume=100, amount=1000, pct_chg=2, turn=1.2,
                pe_ttm=8, pb_mrq=0.8, is_st=0, source="baostock",
                adjust_type="qfq",
            ))
            session.add(FinancialStatementSnapshot(
                code=code, report_period=date(2026, 9, 30),
                ann_date=trade_date, source="tushare_fina_indicator",
                roe=12, revenue_growth=8, profit_growth=9, debt_to_assets=50,
            ))
        session.add(FinancialStatementSnapshot(
            code="sh600000", report_period=date(2026, 6, 30),
            ann_date=date(2026, 8, 20), source="tushare_fina_indicator",
            roe=10, revenue_growth=6, profit_growth=7, debt_to_assets=55,
        ))
        session.add_all([
            DataQuality(code="sh600000", trade_date=trade_date, source="baostock",
                        adjust_type="qfq", quality_status="passed",
                        checks_json="{}", issues_json="[]"),
            DataQuality(code="sz000001", trade_date=trade_date, source="baostock",
                        adjust_type="qfq", quality_status="pending",
                        checks_json="{}", issues_json="[]"),
        ])
        session.commit()
    finally:
        session.close()

    monkeypatch.setattr(screener_api, "SessionLocal", factory)
    router = build_router(lambda: {"id": "user", "role": "user"})
    route = next(item for item in router.routes
                 if getattr(item, "path", None) == "/api/v1/research/screener")
    result = route.endpoint(
        source="baostock", adjust_type="qfq", market=None, industry=None,
        min_price=None, max_price=None, min_pct_chg=None, max_pct_chg=None,
        min_turnover=None, max_turnover=None, min_pe=None, max_pe=None,
        min_pb=None, max_pb=None, min_roe=None, min_revenue_growth=None,
        min_profit_growth=None, max_debt_ratio=None, logic="and", exclude_st=True, limit=100,
    )
    assert [item["code"] for item in result["items"]] == ["sh600000"]
    assert result["condition_logic"] == "and"
    or_result = route.endpoint(
        source="baostock", adjust_type="qfq", market=None, industry=None,
        min_price=11, max_price=None, min_pct_chg=2, max_pct_chg=None,
        min_turnover=None, max_turnover=None, min_pe=None, max_pe=None,
        min_pb=None, min_roe=None, min_revenue_growth=None,
        min_profit_growth=None, max_debt_ratio=None, logic="or",
        exclude_st=True, limit=100,
    )
    assert [item["code"] for item in or_result["items"]] == ["sh600000"]
    assert or_result["condition_logic"] == "or"
    assert result["items"][0]["roe"] == 10
    assert result["items"][0]["fundamental_ann_date"] == "2026-08-20"
    engine.dispose()
