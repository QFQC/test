"""Registry adapter for the declarative V1.3.0 strategy rule builder."""
from __future__ import annotations

from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_registry import register_strategy
from ashare.strategies.strategy_rule_builder import (
    build_rule_strategy_result,
    normalize_strategy_rules,
)


@register_strategy
class RuleComposerStrategy(BaseStrategy):
    name = "rule_composer"
    description = "组合股票池、入场、出场、仓位与风险规则的可复现策略"
    category = "composable"
    default_params = {"rules": None}

    def validate_params(self):
        super().validate_params()
        self.params["rules"] = normalize_strategy_rules(self.params.get("rules"))

    def generate_signals(self, context):
        return build_rule_strategy_result(context, self.params["rules"])
