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
    assert 'limit_source:"baostock_rule_v1"' in PAPER_DASHBOARD_HTML
    assert "免费 Baostock" in PAPER_DASHBOARD_HTML

def test_paper_dashboard_requires_authenticated_user_dependency():
    from ashare.paper_trading.web_ui import build_router

    def require_user():
        return {"id": "test-user"}

    route = next(route for route in build_router(require_user).routes if route.path == "/paper")
    assert any(dependency.call is require_user for dependency in route.dependant.dependencies)


def test_research_dashboard_requires_authenticated_user():
    from ashare.web import app, _current_user

    route = next(route for route in app.routes if getattr(route, "path", None) == "/research")
    assert any(dependency.call is _current_user for dependency in route.dependant.dependencies)


def test_research_dashboard_exposes_candidate_rollout_controls():
    from ashare.web import research_dashboard

    html = research_dashboard({"id": "test-user"}).body.decode("utf-8")
    assert 'id="poolRolloutAccount"' in html
    assert 'id="poolBindRollout"' in html
    assert 'id="poolShadowRecommend"' in html
    assert "/api/v1/models/stock-pool/rollout-account" in html
    assert "/api/v1/models/stock-pool/shadow-predictions" in html
    assert "候选状态：" in html
    assert "净值验证后才晋级" in html
