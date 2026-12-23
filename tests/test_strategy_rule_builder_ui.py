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


def test_strategy_rule_builder_ui_supports_recursive_groups_without_dropping_nested_rules():
    from ashare.strategies.strategy_rule_builder_ui import _RULE_BUILDER_HTML

    assert "function makeGroup(section,parent,initial,depth)" in _RULE_BUILDER_HTML
    assert "function renderNode(section,parent,node,depth)" in _RULE_BUILDER_HTML
    assert "function readNode(node)" in _RULE_BUILDER_HTML
    assert "function moveNode(node,delta)" in _RULE_BUILDER_HTML
    assert 'up.textContent="上移";down.textContent="下移"' in _RULE_BUILDER_HTML
    assert "moveNode(row,-1)" in _RULE_BUILDER_HTML
    assert "moveNode(row,1)" in _RULE_BUILDER_HTML
    assert "moveNode(group,-1)" in _RULE_BUILDER_HTML
    assert "moveNode(group,1)" in _RULE_BUILDER_HTML
    assert "添加子组" in _RULE_BUILDER_HTML
    assert _RULE_BUILDER_HTML.count("data-add-group=") == 3
    assert "makeRow(button.dataset.add,$(button.dataset.add+\"Rows\"))" in _RULE_BUILDER_HTML
    assert "规则分组最多嵌套 4 层" in _RULE_BUILDER_HTML
    assert "规则条件总数不能超过 40" in _RULE_BUILDER_HTML
    assert "该版本包含更深层嵌套规则" not in _RULE_BUILDER_HTML
