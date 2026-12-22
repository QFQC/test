import json

import pytest
from fastapi import HTTPException
from sqlalchemy import column, select

from ashare.data.screener_conditions import (
    build_condition_expression,
    normalize_condition_tree,
)


def test_nested_condition_tree_is_canonical_and_compiles_to_boolean_sql():
    tree = {
        "logic": "or",
        "conditions": [
            {"field": "close", "operator": "gte", "value": 10.5},
            {
                "logic": "and",
                "conditions": [
                    {"field": "market", "operator": "eq", "value": "sh"},
                    {"field": "industry", "operator": "contains", "value": "银行"},
                    {"field": "roe", "operator": "gt", "value": 8},
                ],
            },
        ],
    }
    canonical = normalize_condition_tree(tree)
    assert json.loads(canonical) == tree

    expression = build_condition_expression(
        json.loads(canonical),
        {
            "close": column("close"),
            "market": column("market"),
            "industry": column("industry"),
            "roe": column("roe"),
        },
    )
    sql = str(select(column("code")).where(expression))
    assert " OR " in sql
    assert " AND " in sql
    assert "LIKE" in sql


@pytest.mark.parametrize("tree", [
    {"logic": "xor", "conditions": []},
    {"logic": "and", "conditions": []},
    {"logic": "and", "conditions": [{"field": "unknown", "operator": "eq", "value": 1}]},
    {"logic": "and", "conditions": [{"field": "close", "operator": "contains", "value": "10"}]},
    {"logic": "and", "conditions": [{"field": "close", "operator": "gte", "value": True}]},
    {"logic": "and", "conditions": [{"field": "market", "operator": "eq", "value": "hk"}]},
    {"field": [], "operator": "eq", "value": "sh"},
    {"field": "market", "operator": [], "value": "sh"},
    {"logic": [], "conditions": [{"field": "close", "operator": "gte", "value": 1}]},
    {"field": "industry", "operator": "contains", "value": ""},
    {"field": "close", "operator": "gte", "value": float("nan")},
    {"logic": "and", "conditions": [{"field": "close", "operator": "gte", "value": 1, "extra": 2}]},
])
def test_nested_condition_tree_rejects_invalid_nodes(tree):
    with pytest.raises(HTTPException) as error:
        normalize_condition_tree(tree)
    assert error.value.status_code == 422


def test_nested_condition_tree_rejects_excessive_depth_and_size():
    tree = {"field": "close", "operator": "gte", "value": 1}
    for _ in range(4):
        tree = {"logic": "and", "conditions": [tree]}
    # Four nested groups are allowed.
    assert json.loads(normalize_condition_tree(tree))["logic"] == "and"

    too_deep = {"logic": "and", "conditions": [tree]}
    with pytest.raises(HTTPException, match="最多嵌套"):
        normalize_condition_tree(too_deep)

    too_many = {
        "logic": "or",
        "conditions": [
            {"field": "close", "operator": "gte", "value": index}
            for index in range(21)
        ],
    }
    with pytest.raises(HTTPException, match="1 至 20"):
        normalize_condition_tree(too_many)


def test_nested_condition_tree_rejects_integer_too_large_for_finite_float_conversion():
    tree = {"field": "close", "operator": "gte", "value": 10 ** 10000}

    with pytest.raises(HTTPException) as error:
        normalize_condition_tree(tree)

    assert error.value.status_code == 422
    assert "有限数值" in error.value.detail


def test_nested_condition_tree_rejects_invalid_unicode_before_size_encoding():
    tree = {"field": "industry", "operator": "contains", "value": "\ud800"}

    with pytest.raises(HTTPException) as error:
        normalize_condition_tree(tree)

    assert error.value.status_code == 422
    assert "Unicode" in error.value.detail


@pytest.mark.parametrize("value", ["line\nbreak", "tab\tvalue", "delete\x7fvalue"])
def test_nested_condition_tree_rejects_control_characters_in_text_values(value):
    tree = {"field": "industry", "operator": "contains", "value": value}

    with pytest.raises(HTTPException) as error:
        normalize_condition_tree(tree)

    assert error.value.status_code == 422
    assert "控制字符" in error.value.detail


@pytest.mark.parametrize("value", ["nel\u0085value", "c1\u009fvalue"])
def test_nested_condition_tree_rejects_c1_unicode_control_characters(value):
    tree = {"field": "industry", "operator": "contains", "value": value}

    with pytest.raises(HTTPException) as error:
        normalize_condition_tree(tree)

    assert error.value.status_code == 422
    assert "控制字符" in error.value.detail


@pytest.mark.parametrize("value", ["bank\\u202e偽装", "bank\\u2066hidden\\u2069"])
def test_nested_condition_tree_rejects_bidirectional_text_controls(value):
    tree = {"field": "industry", "operator": "contains", "value": value}

    with pytest.raises(HTTPException) as error:
        normalize_condition_tree(tree)

    assert error.value.status_code == 422
    assert "双向文本控制符" in error.value.detail

def test_contains_operator_escapes_like_wildcards_as_literal_text():
    tree = {
        "field": "industry",
        "operator": "contains",
        "value": r"bank%_\\name",
    }
    canonical = normalize_condition_tree(tree)
    expression = build_condition_expression(
        json.loads(canonical),
        {"industry": column("industry")},
    )

    assert expression.right.value == r"%bank\\%\\_\\\\name%"
    assert expression.modifiers["escape"] == "\\"
