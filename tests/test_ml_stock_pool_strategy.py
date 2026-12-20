import pytest

from ashare.strategies.ml_stock_pool import MLStockPoolStrategy
from ashare.strategies.strategy_registry import strategy_registry


def test_ml_stock_pool_strategy_is_registered():
    assert strategy_registry.contains("ml_stock_pool")


def test_ml_stock_pool_strategy_validates_model_identity():
    with pytest.raises(ValueError, match="pool_id"):
        MLStockPoolStrategy()
    with pytest.raises(ValueError, match="pool_id"):
        MLStockPoolStrategy(pool_id="../unsafe")
    strategy = MLStockPoolStrategy(pool_id="a" * 16, horizon=5, top_n=8)
    assert strategy.params["top_n"] == 8


def test_ml_stock_pool_strategy_rejects_invalid_probability_threshold():
    with pytest.raises(ValueError, match="min_probability"):
        MLStockPoolStrategy(pool_id="a" * 16, min_probability=1.5)
