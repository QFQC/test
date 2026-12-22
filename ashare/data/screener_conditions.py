"""Validated, bounded nested condition trees for the stock screener.

The tree is data, never executable code. Field names and operators are resolved
through explicit allowlists before SQLAlchemy expressions are constructed.
"""
from __future__ import annotations

import json
import math
import unicodedata
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, or_


MAX_GROUP_DEPTH = 4
MAX_CONDITIONS = 40
MAX_GROUP_CHILDREN = 20

NUMERIC_FIELDS = {
    "close", "pct_chg", "turn", "pe_ttm", "pb_mrq",
    "roe", "revenue_growth", "profit_growth", "debt_to_assets",
}
TEXT_FIELDS = {"market", "industry"}
FIELD_OPERATORS = {
    **{field: {"eq", "ne", "gt", "gte", "lt", "lte"} for field in NUMERIC_FIELDS},
    "market": {"eq", "ne"},
    "industry": {"eq", "ne", "contains"},
}


def normalize_condition_tree(tree: Any) -> str:
    """Validate and return canonical JSON for a nested AND/OR condition tree."""
    count = 0

    def visit(node: Any, depth: int) -> dict:
        nonlocal count
        if not isinstance(node, dict):
            raise HTTPException(status_code=422, detail="筛选条件节点必须是 JSON 对象")
        if set(node) == {"logic", "conditions"}:
            if depth > MAX_GROUP_DEPTH:
                raise HTTPException(status_code=422, detail="筛选条件分组最多嵌套 4 层")
            logic = node["logic"]
            children = node["conditions"]
            if not isinstance(logic, str) or logic not in {"and", "or"}:
                raise HTTPException(status_code=422, detail="分组逻辑仅支持 and/or")
            if not isinstance(children, list) or not 1 <= len(children) <= MAX_GROUP_CHILDREN:
                raise HTTPException(status_code=422, detail="每个条件组必须包含 1 至 20 个子条件")
            return {"logic": logic, "conditions": [visit(child, depth + 1) for child in children]}
        if set(node) != {"field", "operator", "value"}:
            raise HTTPException(status_code=422, detail="条件节点必须且只能包含 field/operator/value")
        count += 1
        if count > MAX_CONDITIONS:
            raise HTTPException(status_code=422, detail="筛选条件总数不能超过 40")
        field, operator, value = node["field"], node["operator"], node["value"]
        if not isinstance(field, str) or field not in FIELD_OPERATORS:
            raise HTTPException(status_code=422, detail="存在不支持的筛选字段")
        if not isinstance(operator, str) or operator not in FIELD_OPERATORS[field]:
            raise HTTPException(status_code=422, detail=f"{field} 不支持操作符 {operator}")
        if field in NUMERIC_FIELDS:
            try:
                finite_numeric = (
                    not isinstance(value, bool)
                    and isinstance(value, (int, float))
                    and math.isfinite(value)
                )
            except (OverflowError, TypeError, ValueError):
                finite_numeric = False
            if not finite_numeric:
                raise HTTPException(status_code=422, detail=f"{field} 条件值必须是有限数值")
            numeric_bounds = {
                "close": (0, 10000000), "pct_chg": (-100, 1000),
                "turn": (0, 1000), "pe_ttm": (0, 1000000),
                "pb_mrq": (0, 1000000), "roe": (-1000, 1000),
                "revenue_growth": (-10000, 100000),
                "profit_growth": (-10000, 100000),
                "debt_to_assets": (0, 1000),
            }
            minimum, maximum = numeric_bounds[field]
            if not minimum <= value <= maximum or (field == "close" and value == 0):
                raise HTTPException(status_code=422, detail=f"{field} 条件值超出允许范围")
        else:
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 50:
                raise HTTPException(status_code=422, detail=f"{field} 条件值必须为 1 至 50 个字符")
            value = value.strip()
            bidi_controls = {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
            if (any(unicodedata.category(char) == "Cc" for char in value)
                    or any(unicodedata.bidirectional(char) in bidi_controls for char in value)):
                raise HTTPException(status_code=422, detail=f"{field} 条件值不能包含控制字符或双向文本控制符")
            if field == "market" and value not in {"sh", "sz", "bj"}:
                raise HTTPException(status_code=422, detail="market 仅支持 sh/sz/bj")
        return {"field": field, "operator": operator, "value": value}

    normalized = visit(tree, 1)
    encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    try:
        encoded_size = len(encoded.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise HTTPException(status_code=422, detail="筛选条件包含无效 Unicode 字符") from exc
    if encoded_size > 16384:
        raise HTTPException(status_code=422, detail="嵌套筛选条件不能超过 16 KB")
    return encoded


def build_condition_expression(tree: Any, columns: dict):
    """Compile a previously validated tree into SQLAlchemy boolean expressions."""
    if "logic" in tree:
        children = [build_condition_expression(child, columns) for child in tree["conditions"]]
        return and_(*children) if tree["logic"] == "and" else or_(*children)
    column = columns[tree["field"]]
    operator = tree["operator"]
    value = tree["value"]
    if operator == "eq":
        return column == value
    if operator == "ne":
        return column != value
    if operator == "gt":
        return column > value
    if operator == "gte":
        return column >= value
    if operator == "lt":
        return column < value
    if operator == "lte":
        return column <= value
    if operator == "contains":
        # Escape SQL LIKE wildcards so the user's text is treated literally.
        escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return column.like(f"%{escaped}%", escape="\\")
    raise ValueError("unvalidated condition operator")
