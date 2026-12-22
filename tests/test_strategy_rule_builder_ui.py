from fastapi import HTTPException

from ashare.strategies.strategy_rule_builder_ui import build_router


def test_strategy_rule_builder_page_is_authenticated_and_registered():
    router = build_router(lambda: {"id": "owner-a"})
    routes = [route for route in router.routes if route.path == "/strategies/rule-builder"]
    assert len(routes) == 1
    assert "GET" in routes[0].methods


def test_strategy_rule_builder_page_rejects_missing_owner():
    router = build_router(lambda: None)
    route = next(route for route in router.routes if route.path == "/strategies/rule-builder")
    try:
        route.endpoint(user=None)
    except HTTPException as exc:
        assert exc.status_code == 401
    else:
        raise AssertionError("unauthenticated strategy rule builder must be rejected")


def test_strategy_rule_builder_contains_complete_rule_sections():
    from ashare.strategies.strategy_rule_builder_ui import _RULE_BUILDER_HTML

    for section in ("股票池", "入场规则", "出场规则", "仓位规则", "风险规则"):
        assert section in _RULE_BUILDER_HTML
    assert "/api/v1/strategies/" in _RULE_BUILDER_HTML
