"""Safe declarative rule trees for complete strategy definitions.

Rules are validated data, never Python expressions or executable code. All
market/factor inputs are taken from StrategyContext's point-in-time snapshots.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from typing import Any

import pandas as pd

from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_models import StrategyResult, StrategySignal

MAX_GROUP_DEPTH = 4
MAX_GROUP_CHILDREN = 20
MAX_CONDITIONS = 40
MAX_RULE_BYTES = 32768
_CODE_RE = re.compile(r"^(?:sh|sz|bj)\d{6}$")

NUMERIC_FIELDS = {
    "close", "pct_chg", "volume", "amount", "turn", "pe_ttm", "pb_mrq",
    "roe", "revenue_growth", "profit_growth", "debt_ratio",
}
TEXT_FIELDS = {"market", "industry"}
BOOLEAN_FIELDS = {"is_st"}
FIELD_OPERATORS = {
    **{name: {"eq", "ne", "gt", "gte", "lt", "lte"} for name in NUMERIC_FIELDS},
    **{name: {"eq", "ne"} for name in TEXT_FIELDS | BOOLEAN_FIELDS},
}


def _finite_number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} 必须是有限数值")
    return float(value)


def _normalize_tree(tree: Any) -> dict:
    count = 0

    def visit(node, depth):
        nonlocal count
        if not isinstance(node, dict):
            raise ValueError("策略规则节点必须是 JSON 对象")
        if set(node) == {"logic", "conditions"}:
            if depth > MAX_GROUP_DEPTH:
                raise ValueError("策略规则分组最多嵌套 4 层")
            logic, children = node["logic"], node["conditions"]
            if not isinstance(logic, str) or logic not in {"and", "or"}:
                raise ValueError("策略规则分组逻辑仅支持 and/or")
            if not isinstance(children, list) or not 1 <= len(children) <= MAX_GROUP_CHILDREN:
                raise ValueError("策略规则组必须包含 1 至 20 个子节点")
            return {"logic": logic, "conditions": [visit(child, depth + 1) for child in children]}
        if set(node) != {"field", "operator", "value"}:
            raise ValueError("策略条件必须且只能包含 field/operator/value")
        count += 1
        if count > MAX_CONDITIONS:
            raise ValueError("策略规则条件总数不能超过 40")
        field, operator, value = node["field"], node["operator"], node["value"]
        if not isinstance(field, str) or field not in FIELD_OPERATORS:
            raise ValueError("策略规则包含不支持的数据字段")
        if not isinstance(operator, str) or operator not in FIELD_OPERATORS[field]:
            raise ValueError(f"{field} 不支持该比较操作")
        if field in NUMERIC_FIELDS:
            value = _finite_number(value, field)
        elif field in TEXT_FIELDS:
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
                raise ValueError(f"{field} 条件值必须为 1 至 80 个字符")
            value = value.strip()
            bidi_controls = {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
            if (any(unicodedata.category(char) == "Cc" for char in value)
                    or any(unicodedata.bidirectional(char) in bidi_controls for char in value)):
                raise ValueError(f"{field} 条件值不能包含控制字符或双向文本控制符")
        elif field in BOOLEAN_FIELDS:
            if not isinstance(value, bool):
                raise ValueError("is_st 条件值必须是布尔值")
        return {"field": field, "operator": operator, "value": value}

    normalized = visit(tree, 1)
    encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_RULE_BYTES:
        raise ValueError("策略规则树超过 32 KB 限制")
    return normalized


def normalize_strategy_rules(value: Any) -> dict:
    """Validate stock-pool, entry, exit, position and risk rule sections."""
    if not isinstance(value, dict) or set(value) != {"stock_pool", "entry", "exit", "position", "risk"}:
        raise ValueError("策略规则必须包含且只能包含 stock_pool/entry/exit/position/risk")
    pool = value["stock_pool"]
    if (not isinstance(pool, dict) or not isinstance(pool.get("source"), str)
            or pool.get("source") not in {"context", "explicit"}):
        raise ValueError("股票池来源仅支持 context/explicit")
    if pool["source"] == "context":
        if set(pool) != {"source"}:
            raise ValueError("context 股票池不能附带 codes")
        normalized_pool = {"source": "context"}
    else:
        if set(pool) != {"source", "codes"}:
            raise ValueError("explicit 股票池必须且只能包含 source/codes")
        codes = pool["codes"]
        if (not isinstance(codes, list) or not 1 <= len(codes) <= 1000
                or any(not isinstance(code, str) or not _CODE_RE.fullmatch(code) for code in codes)
                or len(codes) != len(set(codes))):
            raise ValueError("显式股票池必须包含 1 至 1000 个唯一合法证券代码")
        normalized_pool = {"source": "explicit", "codes": sorted(codes)}

    entry = _normalize_tree(value["entry"])
    exit_rule = _normalize_tree(value["exit"])
    position = value["position"]
    if not isinstance(position, dict) or set(position) != {
        "method", "max_position", "max_single_weight", "max_positions"
    }:
        raise ValueError("position 必须包含 method/max_position/max_single_weight/max_positions")
    if position["method"] != "equal_weight":
        raise ValueError("当前规则构建器仅支持 equal_weight 仓位方法")
    max_position = _finite_number(position["max_position"], "max_position")
    max_single = _finite_number(position["max_single_weight"], "max_single_weight")
    max_positions = position["max_positions"]
    if (not 0 < max_position <= 1 or not 0 < max_single <= max_position
            or isinstance(max_positions, bool) or not isinstance(max_positions, int)
            or not 1 <= max_positions <= 1000):
        raise ValueError("仓位上限或最大持仓数量无效")

    risk = value["risk"]
    if not isinstance(risk, dict) or set(risk) != {"exclude_st", "conditions"}:
        raise ValueError("risk 必须包含 exclude_st/conditions")
    if not isinstance(risk["exclude_st"], bool):
        raise ValueError("risk.exclude_st 必须是布尔值")
    risk_conditions = None if risk["conditions"] is None else _normalize_tree(risk["conditions"])
    normalized = {
        "stock_pool": normalized_pool,
        "entry": entry,
        "exit": exit_rule,
        "position": {
            "method": "equal_weight",
            "max_position": max_position,
            "max_single_weight": max_single,
            "max_positions": max_positions,
        },
        "risk": {"exclude_st": risk["exclude_st"], "conditions": risk_conditions},
    }
    encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_RULE_BYTES:
        raise ValueError("策略完整规则超过 32 KB 限制")
    return normalized


def strategy_rules_fingerprint(rules: dict) -> str:
    normalized = normalize_strategy_rules(rules)
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _coerce_bool(value):
    if value is None or pd.isna(value):
        return None
    if isinstance(value, bool):
        return value
    if value == 1 or value == 0:
        return bool(value)
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "y", "是"}:
        return True
    if normalized in {"0", "false", "no", "n", "否"}:
        return False
    return None


def _condition_mask(frame: pd.DataFrame, tree: dict) -> pd.Series:
    if "logic" in tree:
        masks = [_condition_mask(frame, child) for child in tree["conditions"]]
        result = masks[0].copy()
        for mask in masks[1:]:
            result = result & mask if tree["logic"] == "and" else result | mask
        return result.fillna(False)

    field, operator, expected = tree["field"], tree["operator"], tree["value"]
    if field not in frame.columns:
        raise ValueError(f"策略规则依赖字段 {field} 缺失，拒绝执行")
    series = frame[field]
    try:
        if field in NUMERIC_FIELDS:
            actual = pd.to_numeric(series, errors="coerce")
            # Infinity is numeric in pandas but is not valid market evidence.
            actual = actual.replace([float("inf"), float("-inf")], float("nan"))
        elif field in BOOLEAN_FIELDS:
            actual = series.map(_coerce_bool)
        else:
            actual = series.astype("string")
        operations = {
            "eq": lambda: actual == expected,
            "ne": lambda: actual != expected,
            "gt": lambda: actual > expected,
            "gte": lambda: actual >= expected,
            "lt": lambda: actual < expected,
            "lte": lambda: actual <= expected,
        }
        mask = operations[operator]()
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError(f"策略规则字段 {field} 无法按指定类型比较") from exc
    if field in NUMERIC_FIELDS:
        mask = mask & actual.notna()
    elif field in TEXT_FIELDS | BOOLEAN_FIELDS:
        mask = mask & actual.notna()
    return mask.fillna(False).astype(bool)


def _current_position_codes(value) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, dict):
        items = value.keys()
    elif isinstance(value, (list, tuple, set)):
        items = [item.get("code") if isinstance(item, dict) else item for item in value]
    else:
        raise ValueError("StrategyContext.metadata.positions 必须是映射或列表")
    codes = set()
    for code in items:
        if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
            raise ValueError("当前持仓包含无效证券代码")
        if code in codes:
            raise ValueError("当前持仓包含重复证券代码")
        codes.add(code)
    return codes


def _point_in_time_frame(context) -> pd.DataFrame:
    market = context.get_latest_market_data().copy()
    if market.empty or "code" not in market.columns:
        raise ValueError("策略执行缺少信号日期前可用的最新行情")
    market["code"] = market["code"].astype(str)
    if "debt_ratio" not in market.columns and "debt_to_assets" in market.columns:
        market["debt_ratio"] = market["debt_to_assets"]
    if market["code"].duplicated().any():
        raise ValueError("策略行情快照存在重复证券")
    if not market["code"].map(lambda code: bool(_CODE_RE.fullmatch(code))).all():
        raise ValueError("策略行情快照包含无效证券代码，拒绝执行")
    factors = context.get_factor_snapshot()
    if factors is not None and not factors.empty:
        if "code" not in factors.columns:
            raise ValueError("策略因子快照缺少 code")
        factors = factors.copy()
        factors["code"] = factors["code"].astype(str)
        if factors["code"].duplicated().any():
            raise ValueError("策略因子快照存在重复证券")
        extra = [column for column in factors.columns if column != "code" and column not in market.columns]
        if extra:
            market = market.merge(factors[["code", *extra]], on="code", how="left", validate="one_to_one")
    return market


def build_rule_strategy_result(context, rules: dict) -> StrategyResult:
    """Evaluate complete declarative rules against PIT snapshots and positions."""
    rules = normalize_strategy_rules(rules)
    frame = _point_in_time_frame(context)
    pool = rules["stock_pool"]
    if pool["source"] == "explicit":
        codes = set(pool["codes"])
    else:
        context_pool = context.stock_pool
        if not isinstance(context_pool, list) or not context_pool:
            raise ValueError("context 股票池为空，拒绝扩大为全市场")
        if any(not isinstance(code, str) or not _CODE_RE.fullmatch(code) for code in context_pool):
            raise ValueError("context 股票池包含无效证券代码")
        if len(context_pool) != len(set(context_pool)):
            raise ValueError("context 股票池包含重复证券")
        codes = set(context_pool)
    available = set(frame["code"])
    missing = codes - available
    if missing:
        raise ValueError("股票池行情快照缺失证券，拒绝静默缩小股票池")
    frame = frame[frame["code"].isin(codes)].copy()
    if frame.empty:
        raise ValueError("股票池没有可用的 PIT 行情")

    entry_mask = _condition_mask(frame, rules["entry"])
    exit_mask = _condition_mask(frame, rules["exit"])
    risk = rules["risk"]
    risk_mask = (
        _condition_mask(frame, risk["conditions"])
        if risk["conditions"] is not None
        else pd.Series(True, index=frame.index, dtype=bool)
    )
    if risk["exclude_st"]:
        if "is_st" not in frame.columns:
            raise ValueError("ST 风险过滤缺少 is_st 数据，拒绝执行")
        # Unknown/missing ST state is treated as risky and excluded.
        st_mask = frame["is_st"].map(lambda item: True if _coerce_bool(item) is None else _coerce_bool(item))
        risk_mask = risk_mask & ~st_mask

    if not isinstance(context.metadata, dict):
        raise ValueError("StrategyContext.metadata 必须是对象")
    positions = _current_position_codes(context.metadata.get("positions"))
    outside_pool = positions - codes
    if outside_pool:
        raise ValueError("当前策略持仓超出本次股票池，需先处理持仓归属后再执行")
    current_rows = frame[frame["code"].isin(positions)]
    sell_codes = set(current_rows.loc[exit_mask.reindex(current_rows.index, fill_value=False), "code"])
    buy_rows = frame[entry_mask & risk_mask & ~frame["code"].isin(positions)].copy()
    buy_rows = buy_rows.sort_values("code", kind="stable")
    position = rules["position"]
    # Existing holdings inside this strategy's universe consume position slots;
    # only holdings scheduled to exit on this signal date free a slot.
    held_after_exit = (positions & codes) - sell_codes
    available_slots = max(0, position["max_positions"] - len(held_after_exit))
    buy_rows = buy_rows.head(available_slots)
    count = len(buy_rows)
    weight = min(position["max_single_weight"], position["max_position"] / count) if count else 0.0
    execute_date = context.execute_date
    rule_fingerprint = strategy_rules_fingerprint(rules)
    signals = []
    for code in sorted(sell_codes):
        signals.append(StrategySignal(
            code=code, signal_date=context.signal_date, execute_date=execute_date,
            action="sell", reason="rule_composer:exit_match",
            metadata={"rule_fingerprint": rule_fingerprint, "rule_segment": "exit"},
        ))
    for row in buy_rows.to_dict("records"):
        signals.append(StrategySignal(
            code=row["code"], signal_date=context.signal_date, execute_date=execute_date,
            action="buy", reason="rule_composer:entry_match",
            target_weight=weight,
            metadata={"rule_fingerprint": rule_fingerprint, "rule_segment": "entry"},
        ))
    return StrategyResult(
        strategy_name="rule_composer",
        signal_date=context.signal_date,
        execute_date=execute_date,
        signals=signals,
        selected_codes=[item.code for item in signals if item.action == "buy"],
        metadata={
            "rule_fingerprint": rule_fingerprint,
            "stock_pool_count": len(codes),
            "buy_count": count,
            "sell_count": len(sell_codes),
            "position_method": "equal_weight",
            "max_position": position["max_position"],
            "max_single_weight": position["max_single_weight"],
            "point_in_time_snapshot": True,
        },
    )


class RuleComposerStrategy(BaseStrategy):
    """Registry adapter for the existing declarative point-in-time rule builder."""

    name = "rule_composer"
    description = "使用声明式规则组合股票池、入场、退出、仓位与风险约束"
    category = "custom"
    default_params = {"rules": None}

    def validate_params(self):
        super().validate_params()
        if self.params.get("rules") is None:
            raise ValueError("规则构建策略必须配置完整规则树")
        self.params["rules"] = normalize_strategy_rules(self.params["rules"])

    def generate_signals(self, context):
        return build_rule_strategy_result(context, self.params["rules"])
