from ashare.paper_trading.web_ui import PAPER_DASHBOARD_HTML


def test_paper_dashboard_supports_account_scoped_daily_matching():
    assert 'id="executionDate"' in PAPER_DASHBOARD_HTML
    assert 'id="executeMatching"' in PAPER_DASHBOARD_HTML
    assert '"/api/v1/paper/executions/daily"' in PAPER_DASHBOARD_HTML
    assert "account_id:state.selected" in PAPER_DASHBOARD_HTML


def test_paper_dashboard_shows_portfolio_return_and_simulation_only_notice():
    assert "累计盈亏" in PAPER_DASHBOARD_HTML
    assert "收益率" in PAPER_DASHBOARD_HTML
    assert "仅模拟撮合" in PAPER_DASHBOARD_HTML


def test_paper_matching_uses_supported_historical_price_limit_source():
    assert 'limit_source:"tushare_stk_limit"' in PAPER_DASHBOARD_HTML
    assert "需要先配置 Tushare" in PAPER_DASHBOARD_HTML
