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
    from datetime import date, timedelta
    import pandas as pd
    import ashare.strategies.ml_stock_pool as module
    from ashare.ml.stock_pool_pipeline import stock_pool_id, stock_pool_pipeline_fingerprint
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
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=1000),
    }
    monkeypatch.setattr(module, "train_stock_pool_model", lambda *args, **kwargs: {
        "model_version": "logistic-baseline-2", "horizon": 5,
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=1000),
    })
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

def test_ml_stock_pool_strategy_refits_only_with_asof_history_once_per_month(monkeypatch):
    from datetime import date, timedelta
    import pandas as pd
    import ashare.strategies.ml_stock_pool as module
    from ashare.strategies.strategy_context import StrategyContext
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint

    pool_id = "a" * 16
    strategy = MLStockPoolStrategy(pool_id=pool_id, minimum_samples=100)
    strategy._load_model = lambda: {
        "stock_pool_id": pool_id,
        "universe_scope": "user_selected_stock_pool",
        "horizon": 5,
        "stock_pool": ["sh600000"],
        "owner_id": "user-1",
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=100),
    }
    trained_through = []

    def fake_train(history, codes, **kwargs):
        trained_through.append(pd.to_datetime(history["trade_date"]).max().date())
        return {
            "model_version": "test",
            "pipeline_fingerprint": stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=100),
        }

    def fake_predict(history, model, *, limit):
        latest = pd.to_datetime(history["trade_date"]).max().date().isoformat()
        return [{
            "code": "sh600000",
            "trade_date": latest,
            "up_probability": 0.8,
            "risk_level": "中",
            "drivers": [],
        }]

    monkeypatch.setattr(module, "train_stock_pool_model", fake_train)
    monkeypatch.setattr(module, "predict_candidates", fake_predict)
    module._WALK_FORWARD_MODEL_CACHE.clear()

    def context(day):
        dates = pd.date_range(day - timedelta(days=300), day, freq="B")
        bars = pd.DataFrame({
            "code": ["sh600000"] * len(dates),
            "trade_date": dates,
            "open": [10.0] * len(dates),
            "high": [10.2] * len(dates),
            "low": [9.8] * len(dates),
            "close": [10.0] * len(dates),
            "volume": [100000.0] * len(dates),
        })
        return StrategyContext(
            signal_date=day,
            execute_date=day + timedelta(days=1),
            market_data=bars,
            stock_pool=["sh600000"],
        )

    first_day = date(2024, 1, 10)
    first = strategy.generate_signals(context(first_day))
    second_day = date(2024, 1, 11)
    second = strategy.generate_signals(context(second_day))
    assert len(first) == len(second) == 1
    assert trained_through == [first_day, second_day]

    # A separate earlier backtest must not reuse a model cached from Jan 10.
    earlier_day = date(2024, 1, 8)
    earlier = strategy.generate_signals(context(earlier_day))
    assert len(earlier) == 1
    assert trained_through == [first_day, second_day, earlier_day]

    next_month = date(2024, 2, 1)
    third = strategy.generate_signals(context(next_month))
    assert len(third) == 1
    assert trained_through == [first_day, second_day, earlier_day, next_month]


def test_ml_stock_pool_strategy_uses_daily_asof_retraining(monkeypatch):
    from datetime import date, timedelta
    import pandas as pd
    import ashare.strategies.ml_stock_pool as module
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint
    from ashare.strategies.strategy_context import StrategyContext

    pool_id = "b" * 16
    strategy = MLStockPoolStrategy(pool_id=pool_id, minimum_samples=100)
    strategy._load_model = lambda: {
        "stock_pool_id": pool_id, "universe_scope": "user_selected_stock_pool",
        "horizon": 5, "stock_pool": ["sh600000"], "owner_id": "user-1",
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=100),
    }
    fitted_dates = []
    monkeypatch.setattr(module, "train_stock_pool_model", lambda bars, codes, **kwargs: (
        fitted_dates.append(pd.to_datetime(bars["trade_date"]).max().date()) or {
            "pipeline_fingerprint": stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=100)
        }
    ))
    monkeypatch.setattr(module, "predict_candidates", lambda bars, model, *, limit: [{
        "code": "sh600000", "trade_date": pd.to_datetime(bars["trade_date"]).max().date().isoformat(),
        "up_probability": 0.8, "risk_level": "中", "drivers": [],
    }])
    module._WALK_FORWARD_MODEL_CACHE.clear()

    def context(day):
        dates = pd.date_range(day - timedelta(days=300), day, freq="B")
        return StrategyContext(
            signal_date=day, execute_date=day + timedelta(days=1),
            stock_pool=["sh600000"],
            market_data=pd.DataFrame({
                "code": ["sh600000"] * len(dates), "trade_date": dates,
                "open": [10.0] * len(dates), "high": [10.2] * len(dates),
                "low": [9.8] * len(dates), "close": [10.0] * len(dates),
                "volume": [100000.0] * len(dates),
            }),
        )

    first_day = date(2024, 6, 3)
    second_day = date(2024, 6, 4)
    assert strategy.generate_signals(context(first_day))
    assert strategy.generate_signals(context(second_day))
    assert fitted_dates == [first_day, second_day]



def test_ml_stock_pool_strategy_requires_owner_context_before_loading(monkeypatch):
    strategy = MLStockPoolStrategy(pool_id="a" * 16)
    with pytest.raises(ValueError, match="owner_id"):
        strategy._load_model()


def test_ml_stock_pool_strategy_rejects_artifact_owned_by_another_account(
    monkeypatch, tmp_path
):
    import json
    import ashare.strategies.ml_stock_pool as module
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint

    model_path = tmp_path / "private-pool-model.json"
    model_path.write_text(json.dumps({
        "owner_id": "real-owner",
        "stock_pool_id": "a" * 16,
        "universe_scope": "user_selected_stock_pool",
        "horizon": 5,
        "data_source": "baostock",
        "adjust_type": "qfq",
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(
            horizon=5, minimum_samples=1000,
        ),
    }), encoding="utf-8")
    monkeypatch.setattr(
        "ashare.ml.api._stock_pool_model_path",
        lambda pool_id, horizon: model_path,
    )
    strategy = MLStockPoolStrategy(
        pool_id="a" * 16, owner_id="other-owner",
    )
    with pytest.raises(ValueError, match="标识或预测周期"):
        strategy._load_model()
