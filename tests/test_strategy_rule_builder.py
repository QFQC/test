from datetime import date

import pandas as pd
import pytest

from ashare.strategies.strategy_context import StrategyContext
from ashare.strategies.strategy_rule_builder import (
    build_rule_strategy_result,
    normalize_strategy_rules,
    strategy_rules_fingerprint,
)
from ashare.strategies.strategy_version_service import _validate_config


def _rules(pool=None):
    return {
        "stock_pool": pool or {"source": "context"},
        "entry": {"logic": "and", "conditions": [
            {"field": "close", "operator": "gt", "value": 10},
        ]},
        "exit": {"logic": "or", "conditions": [
            {"field": "pct_chg", "operator": "lt", "value": -3},
        ]},
        "position": {
            "method": "equal_weight",
            "max_position": 0.8,
            "max_single_weight": 0.2,
            "max_positions": 10,
        },
        "risk": {
            "exclude_st": True,
            "conditions": {"logic": "and", "conditions": [
                {"field": "roe", "operator": "gt", "value": 0},
            ]},
        },
    }


def _context():
    signal_date = date(2024, 1, 2)
    market = pd.DataFrame([
        {"code": "sh600000", "trade_date": signal_date, "close": 8.0,
         "pct_chg": -4.0, "is_st": False, "market": "sh"},
        {"code": "sh600001", "trade_date": signal_date, "close": 12.0,
         "pct_chg": 2.0, "is_st": False, "market": "sh"},
        {"code": "sh600002", "trade_date": signal_date, "close": 20.0,
         "pct_chg": 3.0, "is_st": True, "market": "sh"},
    ])
    factors = pd.DataFrame([
        {"code": "sh600000", "trade_date": signal_date,
         "report_publish_date": date(2023, 12, 1), "roe": 5.0},
        {"code": "sh600001", "trade_date": signal_date,
         "report_publish_date": date(2023, 12, 1), "roe": 8.0},
        {"code": "sh600002", "trade_date": signal_date,
         "report_publish_date": date(2023, 12, 1), "roe": 12.0},
    ])
    return StrategyContext(
        signal_date=signal_date,
        execute_date=date(2024, 1, 3),
        market_data=market,
        factor_data=factors,
        stock_pool=["sh600000", "sh600001", "sh600002"],
        metadata={"positions": [{"code": "sh600000", "quantity": 100}]},
    )


def test_rule_composer_generates_entry_exit_and_position_signals():
    result = build_rule_strategy_result(_context(), _rules())
    actions = {(item.code, item.action): item for item in result.signals}

    assert set(actions) == {
        ("sh600000", "sell"),
        ("sh600001", "buy"),
    }
    assert actions[("sh600001", "buy")].target_weight == pytest.approx(0.2)
    assert result.metadata["point_in_time_snapshot"] is True
    assert len(result.metadata["rule_fingerprint"]) == 64


def test_rule_composer_is_registered_and_strategy_versions_accept_rules():
    params, _, digest = _validate_config("rule_composer", {"rules": _rules()})
    assert params["rules"]["stock_pool"]["source"] == "context"
    assert len(digest) == 64


def test_explicit_stock_pool_rejects_missing_market_snapshot_member():
    rules = _rules({"source": "explicit", "codes": ["sh600000", "sh600009"]})
    with pytest.raises(ValueError, match="缺失证券"):
        build_rule_strategy_result(_context(), rules)


def test_missing_st_state_fails_closed_when_st_exclusion_is_enabled():
    context = _context()
    context.market_data = context.market_data.drop(columns=["is_st"])
    with pytest.raises(ValueError, match="ST 风险过滤缺少"):
        build_rule_strategy_result(context, _rules())


@pytest.mark.parametrize("bad_rules", [
    {},
    {**_rules(), "stock_pool": {"source": "explicit", "codes": ["sh600000", "sh600000"]}},
    {**_rules(), "position": {**_rules()["position"], "max_single_weight": 0.9}},
    {**_rules(), "risk": {"exclude_st": "true", "conditions": None}},
    {**_rules(), "entry": {"field": "close", "operator": "__import__", "value": 1}},
    {**_rules(), "entry": {"field": "unknown_column", "operator": "eq", "value": 1}},
])
def test_rule_composer_rejects_invalid_rule_contracts(bad_rules):
    with pytest.raises(ValueError):
        normalize_strategy_rules(bad_rules)


def test_rule_composer_fingerprint_is_canonical():
    first = _rules()
    second = _rules()
    assert strategy_rules_fingerprint(first) == strategy_rules_fingerprint(second)


def test_rule_composer_rejects_unknown_boolean_st_value():
    context = _context()
    context.market_data["is_st"] = context.market_data["is_st"].astype(object)
    context.market_data["is_st"] = context.market_data["is_st"].astype(object)
    context.market_data.loc[context.market_data["code"] == "sh600001", "is_st"] = "unknown"
    result = build_rule_strategy_result(context, _rules())
    assert "sh600001" not in result.selected_codes


def test_existing_non_exit_holdings_consume_max_position_slots():
    context = _context()
    context.metadata["positions"] = [{"code": "sh600000", "quantity": 100}]
    rules = _rules()
    rules["exit"] = {"logic": "and", "conditions": [
        {"field": "pct_chg", "operator": "lt", "value": -10},
    ]}
    rules["position"]["max_positions"] = 1
    result = build_rule_strategy_result(context, rules)
    assert result.selected_codes == []
    assert not any(item.action == "buy" for item in result.signals)


def test_rule_composer_rejects_owned_positions_outside_current_strategy_pool():
    context = _context()
    context.metadata["positions"] = [{"code": "sh600009", "quantity": 100}]
    with pytest.raises(ValueError, match="持仓超出本次股票池"):
        build_rule_strategy_result(context, _rules())


@pytest.mark.parametrize("field", ["close", "roe"])
def test_rule_composer_treats_infinite_numeric_evidence_as_missing(field):
    context = _context()
    if field == "close":
        context.market_data.loc[
            context.market_data["code"] == "sh600001", "close"
        ] = float("inf")
    else:
        context.factor_data.loc[
            context.factor_data["code"] == "sh600001", "roe"
        ] = float("inf")

    result = build_rule_strategy_result(context, _rules())
    assert "sh600001" not in result.selected_codes


def test_rule_composer_rejects_malformed_codes_in_market_snapshot():
    context = _context()
    context.market_data.loc[context.market_data.index[0], "code"] = "not-a-security"
    with pytest.raises(ValueError, match="无效证券代码"):
        build_rule_strategy_result(context, _rules())


@pytest.mark.parametrize("value", ["nel\u0085value", "c1\u009fvalue"])
def test_rule_composer_rejects_c1_unicode_control_characters_in_text_conditions(value):
    rules = _rules()
    rules["entry"] = {"field": "industry", "operator": "eq", "value": value}
    with pytest.raises(ValueError, match="控制字符"):
        normalize_strategy_rules(rules)


@pytest.mark.parametrize("value", ["bank\u202e偽装", "bank\u2066hidden\u2069"])
def test_rule_composer_rejects_bidirectional_text_controls(value):
    rules = _rules()
    rules["entry"] = {"field": "industry", "operator": "eq", "value": value}

    with pytest.raises(ValueError, match="双向文本控制符"):
        normalize_strategy_rules(rules)


def test_rule_composer_enforces_group_depth_boundary():
    leaf = {"field": "close", "operator": "gt", "value": 10}
    allowed = leaf
    for _ in range(4):
        allowed = {"logic": "and", "conditions": [allowed]}
    rules = _rules()
    rules["entry"] = allowed
    normalize_strategy_rules(rules)

    too_deep = {"logic": "and", "conditions": [allowed]}
    rules["entry"] = too_deep
    with pytest.raises(ValueError, match="最多嵌套 4 层"):
        normalize_strategy_rules(rules)


def test_rule_composer_enforces_condition_count_boundary():
    rules = _rules()
    rules["entry"] = {
        "logic": "and",
        "conditions": [
            {"logic": "and", "conditions": [
                {"field": "close", "operator": "gt", "value": index}
                for index in range(20)
            ]},
            {"logic": "or", "conditions": [
                {"field": "volume", "operator": "gt", "value": index}
                for index in range(20)
            ]},
        ],
    }
    # Exactly 40 nested conditions remain valid.
    normalize_strategy_rules(rules)
    # The first condition beyond the documented limit is rejected.
    rules["entry"]["conditions"].append({
        "logic": "and",
        "conditions": [
            {"field": "turnover", "operator": "gt", "value": 1}
        ],
    })
    with pytest.raises(ValueError, match="条件总数不能超过 40"):
        normalize_strategy_rules(rules)
