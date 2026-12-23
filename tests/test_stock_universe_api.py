from fastapi.testclient import TestClient

from ashare import web


def test_stock_universe_api_requires_authentication(monkeypatch):
    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    response = TestClient(web.app).get("/api/v1/research/universe")
    assert response.status_code == 401


def test_stock_universe_router_exposes_paged_filtered_endpoint():
    from ashare.data.stock_universe_api import build_router

    router = build_router(lambda: {"id": "test-user", "role": "user"})
    route = next(
        item for item in router.routes
        if getattr(item, "path", None) == "/api/v1/research/universe"
    )
    assert "GET" in route.methods
    assert route.endpoint.__name__ == "list_research_universe"


def test_v130_terminal_requires_login_and_contains_thirteen_navigation_pages():
    client = TestClient(web.app)
    assert client.get("/terminal").status_code == 401

    web.app.dependency_overrides[web._current_user] = lambda: {
        "id": "terminal-test-user", "role": "user",
    }
    try:
        response = client.get("/terminal")
    finally:
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    assert response.text.split("</nav>",1)[0].count('data-page="') == 13
    assert response.text.count('id="trading"') == 1
    assert 'id="tradingStatus"' in response.text
    assert "/api/v1/research/universe?" in response.text
    assert "/api/v1/stocks/" in response.text and "/money-flow?" in response.text
    assert "candlestickChart" in response.text
    assert "chartAdjust" in response.text
    assert "chartPeriod" in response.text
    assert "chartShowEMA" in response.text
    assert "chartShowMACD" in response.text
    assert "chartShowRSI" in response.text
    assert " · 开 " in response.text
    assert " · 高 " in response.text
    assert " · 低 " in response.text
    assert " · 收 " in response.text
    assert "chartResetView" in response.text
    assert "bindChartInteractions" in response.text
    assert "chartCrosshairV" in response.text
    assert "pointermove" in response.text
    assert "pointerdown" in response.text
    assert "passive:false" in response.text
    assert "EMA(12,26)" in response.text or "EMA12/26" in response.text
    assert "aggregateChartBars" in response.text
    assert "screenLogic" in response.text
    assert "screenSave" in response.text
    assert "screenSavedLoad" in response.text
    assert "满足任一条件（OR）" in response.text
    assert '"weekly"' in response.text and '"monthly"' in response.text
    assert "quality_policy" in response.text
    assert "/api/v1/market/daily-bars?" in response.text
    assert "MA5" in response.text and "MA20" in response.text
    assert "/api/v1/watchlists" in response.text
    assert "/api/v1/research/screener?" in response.text
    assert "PIT 门禁筛选" in response.text
    assert "/api/v1/paper/accounts" in response.text
    assert "/api/v1/models/stock-pool/lifecycle?" in response.text
    assert "/api/v1/backtests/runs?" in response.text
    assert "新建历史回测" in response.text
    assert "backtestExecute" in response.text
    assert "/trade-preview?artifact_name=" in response.text
    assert "trade_previews" in response.text
    assert "backtestSavedStrategy" in response.text
    assert "backtestBenchmark" in response.text
    assert "backtestSignalAdjust" in response.text
    assert "backtestExecutionAdjust" in response.text
    assert "backtestCommissionRate" in response.text
    assert "backtestStampDuty" in response.text
    assert "backtestSlippage" in response.text
    assert "strategy_definition_id" in response.text
    assert "个人策略编辑与版本管理" in response.text
    assert "/api/v1/strategies" in response.text
    assert '/api/v1/backtests/runs",{method:"POST"' in response.text
    assert "/api/v1/research/data-center/sources" in response.text
    assert "/api/v1/research/data-center/quality" in response.text
    assert "/api/v1/research/data-center/tasks" in response.text
    assert "/api/v1/research/data-center/coverage" in response.text
    assert "/api/v1/auth/me" in response.text
    assert "/api/v1/auth/change-password" in response.text
    assert "AI 研究助手" in response.text
    assert "尚未配置可调用的生成式 AI" in response.text
    assert "当前质量汇总中没有非通过状态记录" in response.text
    assert "/api/v1/stocks/" in response.text and "/fundamentals" in response.text
    assert "模拟入金" in response.text and "模拟出金" in response.text
    assert "/orders" in response.text and "/fills?limit=100" in response.text
    assert "提交模拟委托" in response.text and "撤单" in response.text
    assert "历史净值曲线" in response.text
    assert "paperNavLoad" in response.text
    assert "/api/v1/research/notes" in response.text
    assert "researchNoteSave" in response.text
    assert "研究笔记与证据" in response.text
    assert "researchNoteCancel" in response.text
    assert "editingResearchNoteId" in response.text
    assert "method:\"PATCH\"" in response.text
    assert "textContent=\"编辑\"" in response.text
    assert '/nav?' in response.text
    assert "个人价格阈值规则" in response.text
    assert "priceAlertCreate" in response.text
    assert "priceAlertReadAll" in response.text
    assert "演示" not in response.text


def test_stock_universe_returns_only_explicitly_passed_latest_unadjusted_bars(monkeypatch):
    from datetime import date
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from ashare.database import Base, DataQuality, DailyBar, Stock
    import ashare.data.stock_universe_api as universe_api

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        Stock.__table__, DailyBar.__table__, DataQuality.__table__,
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
        session.add_all([
            DailyBar(code="sh600000", trade_date=trade_date, open=10, high=11,
                     low=9, close=10.5, volume=100, amount=1000,
                     tradestatus=1, pct_chg=2, source="baostock",
                     adjust_type="none"),
            DailyBar(code="sz000001", trade_date=trade_date, open=10, high=11,
                     low=9, close=10.5, volume=100, amount=1000,
                     tradestatus=1, pct_chg=2, source="baostock",
                     adjust_type="none"),
        ])
        session.add_all([
            DataQuality(code="sh600000", trade_date=trade_date, source="baostock",
                        adjust_type="none", quality_status="passed",
                        checks_json="{}", issues_json="[]"),
            DataQuality(code="sz000001", trade_date=trade_date, source="baostock",
                        adjust_type="none", quality_status="pending",
                        checks_json="{}", issues_json="[]"),
        ])
        session.commit()
    finally:
        session.close()

    monkeypatch.setattr(universe_api, "SessionLocal", factory)
    router = universe_api.build_router(lambda: {"id": "test-user", "role": "user"})
    route = next(item for item in router.routes
                 if getattr(item, "path", None) == "/api/v1/research/universe")
    result = route.endpoint(
        q=None, market=None, industry=None, listing_status="listed",
        trading_status=None, source="baostock", page=1, page_size=50,
        sort_by="code", sort_order="asc",
    )
    assert result["total"] == 1
    assert [item["code"] for item in result["items"]] == ["sh600000"]
    assert result["items"][0]["quality_status"] == "passed"
    engine.dispose()


def test_data_center_router_requires_authenticated_dependency():
    from ashare.data.data_center_api import build_router

    router = build_router(lambda: {"id": "user", "role": "user"})
    paths = {item.path for item in router.routes}
    assert {
        "/api/v1/research/data-center/sources",
        "/api/v1/research/data-center/tasks",
        "/api/v1/research/data-center/quality",
        "/api/v1/research/data-center/coverage",
    }.issubset(paths)
    resume_route = next(item for item in router.routes if item.path.endswith("/tasks/{task_id}/resume"))
    assert "POST" in resume_route.methods
    assert all("GET" in item.methods for item in router.routes if item is not resume_route)


def test_data_center_endpoints_require_authentication(monkeypatch):
    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    client = TestClient(web.app)
    for path in (
        "/api/v1/research/data-center/sources",
        "/api/v1/research/data-center/tasks",
        "/api/v1/research/data-center/quality",
        "/api/v1/research/data-center/coverage",
    ):
        assert client.get(path).status_code == 401
