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



def test_ml_stock_pool_strategy_ignores_stale_last_bar(monkeypatch):
    from datetime import date
    import pandas as pd
    import ashare.strategies.ml_stock_pool as module
    from ashare.ml.stock_pool_pipeline import stock_pool_id
    from ashare.strategies.strategy_context import StrategyContext

    codes = ["sh600000"]
    pool_id = stock_pool_id(codes, "user-1")
    strategy = MLStockPoolStrategy(pool_id=pool_id)
    strategy._load_model = lambda: {
        "stock_pool": codes,
        "stock_pool_id": pool_id,
        "owner_id": "user-1",
        "universe_scope": "user_selected_stock_pool",
        "horizon": 5,
    }
    monkeypatch.setattr(module, "predict_candidates", lambda *args, **kwargs: [{
        "code": "sh600000", "trade_date": "2024-04-30",
        "up_probability": 0.9, "risk_level": "中",
    }])
    context = StrategyContext(
        signal_date=date(2024, 5, 1),
        execute_date=date(2024, 5, 2),
        stock_pool=codes,
        market_data=pd.DataFrame([{
            "code": "sh600000", "trade_date": pd.Timestamp("2024-04-30"),
            "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
            "volume": 1000.0,
        }]),
    )
    assert strategy.generate_signals(context) == []
