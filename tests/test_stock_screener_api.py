from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, DataQuality, DailyBar, DailyPriceLimit, FinancialStatementSnapshot, Stock
from ashare.data.stock_screener_api import build_router


def test_screener_requires_passed_quality_and_strictly_prior_financial_announcement(monkeypatch):
    import pytest
    import ashare.data.stock_screener_api as screener_api

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        Stock.__table__, DailyBar.__table__, DataQuality.__table__, DailyPriceLimit.__table__,
        FinancialStatementSnapshot.__table__,
    ])
    from sqlalchemy import text
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE stock_screener_runs (
                id CHAR(36) PRIMARY KEY, owner_id VARCHAR(64) NOT NULL,
                scanned_at DATETIME NOT NULL, source VARCHAR(30) NOT NULL,
                adjust_type VARCHAR(8) NOT NULL, criteria_json JSON NOT NULL,
                result_count INTEGER NOT NULL, matched_codes_json JSON NOT NULL,
                quality_policy VARCHAR(255) NOT NULL,
                financial_pit_policy VARCHAR(255) NOT NULL
            )
        """))
        connection.execute(text("""
            CREATE TABLE stock_screener_run_results (
                run_id CHAR(36) NOT NULL, owner_id VARCHAR(64) NOT NULL,
                ordinal INTEGER NOT NULL, code VARCHAR(16) NOT NULL,
                result_json JSON NOT NULL, PRIMARY KEY (run_id,ordinal)
            )
        """))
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
                pe_ttm=8, pb_mrq=0.8, is_st=0, tradestatus=1, source="baostock",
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
        session.add(DailyPriceLimit(
            code="sh600000", trade_date=trade_date, source="baostock",
            upper_limit=11.0, lower_limit=9.0, security_status="active",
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
        min_profit_growth=None, max_debt_ratio=None, logic="and", condition_groups=None, exclude_st=True, limit=100,
        user={"id": "user", "role": "user"},
    )
    assert [item["code"] for item in result["items"]] == ["sh600000"]
    assert result["condition_logic"] == "and"
    or_result = route.endpoint(
        source="baostock", adjust_type="qfq", market=None, industry=None,
        min_price=11, max_price=None, min_pct_chg=2, max_pct_chg=None,
        min_turnover=None, max_turnover=None, min_pe=None, max_pe=None,
        min_pb=None, max_pb=None, min_roe=None, min_revenue_growth=None,
        min_profit_growth=None, max_debt_ratio=None, logic="or", condition_groups=None,
        exclude_st=True, limit=100, user={"id": "user", "role": "user"},
    )
    assert [item["code"] for item in or_result["items"]] == ["sh600000"]
    assert or_result["condition_logic"] == "or"
    nested_result = route.endpoint(
        source="baostock", adjust_type="qfq", market=None, industry=None,
        min_price=None, max_price=None, min_pct_chg=None, max_pct_chg=None,
        min_turnover=None, max_turnover=None, min_pe=None, max_pe=None,
        min_pb=None, max_pb=None, min_roe=None, min_revenue_growth=None,
        min_profit_growth=None, max_debt_ratio=None, logic="and",
        condition_groups=__import__("json").dumps({
            "logic": "or",
            "conditions": [
                {"field": "close", "operator": "gt", "value": 11},
                {"logic": "and", "conditions": [
                    {"field": "market", "operator": "eq", "value": "sh"},
                    {"field": "roe", "operator": "gt", "value": 9},
                ]},
            ],
        }),
        exclude_st=True, limit=100, user={"id": "user", "role": "user"},
    )
    assert [item["code"] for item in nested_result["items"]] == ["sh600000"]
    assert nested_result["condition_groups"]["logic"] == "or"
    assert result["items"][0]["roe"] == 10
    assert result["items"][0]["fundamental_ann_date"] == "2026-08-20"
    history = next(item for item in router.routes
                   if getattr(item, "path", None) == "/api/v1/research/screener/history")
    history_result = history.endpoint(limit=20, user={"id": "user", "role": "user"})
    assert len(history_result["items"]) == 3
    assert all(item["matched_codes"] == ["sh600000"] for item in history_result["items"])
    assert any(item["criteria"].get("condition_groups", {}).get("logic") == "or"
               for item in history_result["items"])
    assert {item["criteria"]["logic"] for item in history_result["items"]} == {"and", "or"}
    detail = next(item for item in router.routes
                  if getattr(item, "path", None) == "/api/v1/research/screener/history/{run_id}")
    detail_result = detail.endpoint(result["run_id"], user={"id": "user", "role": "user"})
    assert detail_result["result_count"] == 1
    assert detail_result["results"] == result["items"]
    assert detail_result["results"][0]["fundamental_ann_date"] == "2026-08-20"
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as owner_error:
        detail.endpoint(result["run_id"], user={"id": "other-user", "role": "user"})
    assert owner_error.value.status_code == 404
    with factory.begin() as session:
        session.execute(text("""
            UPDATE stock_screener_run_results
            SET result_json=:payload
            WHERE run_id=:run_id AND ordinal=0
        """), {"payload": '{"code":"sz000001"}', "run_id": result["run_id"]})
    with pytest.raises(HTTPException) as corrupt_error:
        detail.endpoint(result["run_id"], user={"id": "user", "role": "user"})
    assert corrupt_error.value.status_code == 409
    engine.dispose()



def test_saved_screener_crud_is_owner_scoped_and_validates_criteria(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from sqlalchemy import text

    import ashare.data.stock_screener_api as screener_api
    from ashare.data.stock_screener_api import SavedScanPayload

    engine = create_engine("sqlite://")
    factory = sessionmaker(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE app_users (id VARCHAR(64) PRIMARY KEY)
        """))
        connection.execute(text("""
            CREATE TABLE stock_saved_scans (
                id CHAR(36) PRIMARY KEY,
                owner_id VARCHAR(64) NOT NULL,
                name VARCHAR(100) NOT NULL,
                criteria_json JSON NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                UNIQUE(owner_id, name)
            )
        """))
        connection.execute(text("INSERT INTO app_users(id) VALUES ('alice'), ('bob')"))

    monkeypatch.setattr(screener_api, "SessionLocal", factory)
    router = build_router(lambda: {"id": "alice", "role": "user"})
    routes = {(route.path, tuple(sorted(route.methods or []))): route.endpoint
              for route in router.routes if getattr(route, "methods", None)}
    create = routes[("/api/v1/research/screener/saved", ("POST",))]
    list_items = routes[("/api/v1/research/screener/saved", ("GET",))]
    update = routes[("/api/v1/research/screener/saved/{scan_id}", ("PATCH",))]
    delete = routes[("/api/v1/research/screener/saved/{scan_id}", ("DELETE",))]
    copy = routes[("/api/v1/research/screener/saved/{scan_id}/copy", ("POST",))]

    created = create(
        SavedScanPayload(name="低估值银行", criteria={"market": "sh", "min_pe": 5, "max_pe": 12,
                                                     "logic": "or", "exclude_st": True,
                                                     "condition_groups": {"logic": "and", "conditions": [
                                                         {"field": "roe", "operator": "gte", "value": 8},
                                                         {"field": "industry", "operator": "contains", "value": "银行"},
                                                     ]}}),
        user={"id": "alice", "role": "user"},
    )
    scan_id = created["id"]
    assert created["criteria"]["logic"] == "or"
    assert created["criteria"]["condition_groups"]["logic"] == "and"

    assert len(list_items(user={"id": "alice", "role": "user"})["items"]) == 1

    copied = copy(scan_id, screener_api.SavedScanCopyPayload(name="低估值银行副本"),
                  user={"id": "alice", "role": "user"})
    assert copied["id"] != scan_id
    assert copied["criteria"] == created["criteria"]
    assert len(list_items(user={"id": "alice", "role": "user"})["items"]) == 2
    assert list_items(user={"id": "bob", "role": "user"})["items"] == []

    with pytest.raises(HTTPException) as owner_update:
        update(scan_id, SavedScanPayload(name="越权修改", criteria={}),
               user={"id": "bob", "role": "user"})
    assert owner_update.value.status_code == 404

    with pytest.raises(HTTPException) as owner_copy:
        copy(scan_id, screener_api.SavedScanCopyPayload(name="越权副本"),
             user={"id": "bob", "role": "user"})
    assert owner_copy.value.status_code == 404

    with pytest.raises(HTTPException) as owner_delete:
        delete(scan_id, user={"id": "bob", "role": "user"})
    assert owner_delete.value.status_code == 404

    with pytest.raises(HTTPException) as invalid:
        create(SavedScanPayload(name="非法条件", criteria={"logic": "xor"}),
               user={"id": "alice", "role": "user"})
    assert invalid.value.status_code == 422

    changed = update(
        scan_id,
        SavedScanPayload(name="低估值银行精选", criteria={"market": "sh", "min_pe": 4}),
        user={"id": "alice", "role": "user"},
    )
    assert changed["name"] == "低估值银行精选"
    assert changed["criteria"] == {"market": "sh", "min_pe": 4}

    assert delete(scan_id, user={"id": "alice", "role": "user"})["deleted"] is True
    remaining = list_items(user={"id": "alice", "role": "user"})["items"]
    assert len(remaining) == 1
    assert remaining[0]["name"] == "低估值银行副本"
    engine.dispose()
