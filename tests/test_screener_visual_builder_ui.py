from ashare.v130_terminal import TERMINAL_HTML


def test_screener_has_structured_condition_tree_controls():
    assert 'id="screenVisualBuilder"' in TERMINAL_HTML
    assert 'id="screenAddCondition"' in TERMINAL_HTML
    assert 'id="screenAddGroup"' in TERMINAL_HTML
    assert 'id="screenVisualApply"' in TERMINAL_HTML
    assert "screenNumericFields" in TERMINAL_HTML
    assert "screenApiNode" in TERMINAL_HTML
    assert "screenConditionCount" in TERMINAL_HTML


def test_screener_visual_tree_uses_server_supported_fields_and_operators():
    for field in (
        "close", "pct_chg", "turn", "pe_ttm", "pb_mrq",
        "roe", "revenue_growth", "profit_growth", "debt_to_assets",
        "market", "industry",
    ):
        assert f'"{field}"' in TERMINAL_HTML
    for operator in ("eq", "ne", "gt", "gte", "lt", "lte", "contains"):
        assert f'"{operator}"' in TERMINAL_HTML


def test_saved_screener_condition_tree_restores_visual_editor():
    assert "loadScreenVisualTree(c.condition_groups||null)" in TERMINAL_HTML
    assert 'criteria.condition_groups=JSON.parse(nested)' in TERMINAL_HTML


def test_screener_visual_builder_fails_closed_on_empty_values():
    assert "请为数值条件填写有效数字" in TERMINAL_HTML
    assert "请为文本条件填写有效值" in TERMINAL_HTML
    assert 'if(!syncScreenVisualJson())throw new Error(screenVisualError' in TERMINAL_HTML


def test_screener_rebuilds_value_control_for_field_type_changes():
    assert 'node.field==="market"?"sh":screenNumericFields.includes(node.field)?10:"";renderScreenVisualBuilder()' in TERMINAL_HTML


def test_screener_visual_tree_enforces_server_shape_limits_before_submission():
    assert "function screenApiNode(node,depth=1,state={count:0})" in TERMINAL_HTML
    assert "条件分组最多嵌套 4 层" in TERMINAL_HTML
    assert "每个条件组必须包含 1 至 20 个子节点" in TERMINAL_HTML
    assert "条件总数不能超过 40 条" in TERMINAL_HTML
    assert 'if(!["and","or"].includes(node.logic))' in TERMINAL_HTML


def test_screener_visual_builder_validates_leaf_shape_and_field_operator_pair():
    assert 'Object.keys(node).sort().join(",")!=="field,operator,value"' in TERMINAL_HTML
    assert 'if(!Object.prototype.hasOwnProperty.call(screenFieldLabels,node.field))' in TERMINAL_HTML
    assert 'if(!allowed.includes(node.operator))' in TERMINAL_HTML
    assert 'node.field==="market"&&!["sh","sz","bj"].includes(value)' in TERMINAL_HTML


def test_screener_visual_builder_rejects_malformed_group_shape():
    assert 'Object.keys(node).sort().join(",")!=="conditions,logic"' in TERMINAL_HTML
    assert '||!Array.isArray(node.conditions)' in TERMINAL_HTML


def test_screener_visual_builder_exposes_clear_condition_tree_action():
    from pathlib import Path
    source = Path("ashare/v130_terminal.py").read_text(encoding="utf-8")
    assert 'id="screenClearVisual">清空条件树</button>' in source
    assert '$("screenClearVisual").addEventListener("click"' in source
    assert '可视化条件树已清空；其他筛选项保持不变。' in source


def test_screener_visual_conditions_can_be_reordered_without_changing_their_values():
    assert 'moveUp.textContent="上移"' in TERMINAL_HTML
    assert 'moveDown.textContent="下移"' in TERMINAL_HTML
    assert 'group.conditions.splice(current-1,0,node)' in TERMINAL_HTML
    assert 'group.conditions.splice(current+1,0,node)' in TERMINAL_HTML
    assert 'moveUp.disabled=index<=0' in TERMINAL_HTML
    assert 'moveDown.disabled=index<0||index>=group.conditions.length-1' in TERMINAL_HTML


def test_screener_nested_condition_groups_can_be_reordered():
    assert 'moveUp.textContent="分组上移"' in TERMINAL_HTML
    assert 'moveDown.textContent="分组下移"' in TERMINAL_HTML
    assert 'moveGroup(-1)' in TERMINAL_HTML
    assert 'moveGroup(1)' in TERMINAL_HTML
    assert 'moveUp.disabled=groupIndex<=0' in TERMINAL_HTML
    assert 'moveDown.disabled=groupIndex<0||groupIndex>=siblings.length-1' in TERMINAL_HTML
