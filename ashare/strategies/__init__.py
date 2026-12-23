"""Built-in strategy package and registry bootstrap."""
from .strategy_registry import strategy_registry
from .mid_fundamental_trend import FundamentalTrendStrategy
from .mid_multi_factor import MultiFactorStrategy
from .mid_valuation_quality import ValuationQualityStrategy
from .ml_stock_pool import MLStockPoolStrategy
from .short_ma_alignment import MovingAverageAlignmentStrategy
from .short_momentum_breakout import MomentumBreakoutStrategy
from .short_trend_pullback import TrendPullbackStrategy
from .short_volume_price import VolumePriceResonanceStrategy
from .strategy_rule_builder import RuleComposerStrategy

_BUILTIN_STRATEGIES = (
    FundamentalTrendStrategy, MultiFactorStrategy, ValuationQualityStrategy,
    MLStockPoolStrategy, MovingAverageAlignmentStrategy, MomentumBreakoutStrategy,
    TrendPullbackStrategy, VolumePriceResonanceStrategy, RuleComposerStrategy,
)
for _strategy_class in _BUILTIN_STRATEGIES:
    if not strategy_registry.contains(_strategy_class.name):
        strategy_registry.register(_strategy_class)

__all__ = ["strategy_registry"]
