from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_context import StrategyContext
from ashare.strategies.strategy_models import (
    StrategySignal,
    StrategyResult,
)
from ashare.strategies.strategy_registry import (
    strategy_registry,
    register_strategy,
)


__all__ = [
    "BaseStrategy",
    "StrategyContext",
    "StrategySignal",
    "StrategyResult",
    "strategy_registry",
    "register_strategy",
]

# 具体策略导入时自动完成注册
from ashare.strategies.short_momentum_breakout import MomentumBreakoutStrategy
from ashare.strategies.short_ma_alignment import MovingAverageAlignmentStrategy
from ashare.strategies.short_volume_price import VolumePriceResonanceStrategy
from ashare.strategies.short_trend_pullback import TrendPullbackStrategy
from ashare.strategies.mid_multi_factor import MultiFactorStrategy
from ashare.strategies.mid_fundamental_trend import FundamentalTrendStrategy

from ashare.strategies.mid_valuation_quality import ValuationQualityStrategy
from ashare.strategies.ml_stock_pool import MLStockPoolStrategy

strategy_registry.register(MLStockPoolStrategy)

from ashare.strategies.rule_composer import RuleComposerStrategy
