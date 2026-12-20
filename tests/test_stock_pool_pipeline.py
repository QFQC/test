import pandas as pd
import pytest

from ashare.ml.stock_pool_pipeline import (
    filter_stock_pool_bars,
    normalize_stock_pool,
    stock_pool_id,
    stock_pool_pipeline_fingerprint,
)


def test_normalize_stock_pool_adds_exchange_prefix_and_preserves_order():
    assert normalize_stock_pool(["600000", "000001", "830799", "920002"]) == [
        "sh600000", "sz000001", "bj830799", "bj920002"
    ]


def test_normalize_stock_pool_rejects_duplicates_and_oversized_pool():
    with pytest.raises(ValueError, match="重复"):
        normalize_stock_pool(["sh600000", "600000"])
    with pytest.raises(ValueError, match="最多支持"):
        normalize_stock_pool([f"sh{index:06d}" for index in range(101)])


def test_stock_pool_id_is_order_independent():
    assert stock_pool_id(["sh600000", "sz000001"]) == stock_pool_id(
        ["sz000001", "sh600000"]
    )


def test_filter_stock_pool_bars_rejects_missing_history():
    bars = pd.DataFrame([{
        "code": "sh600000", "trade_date": "2024-01-02",
        "open": 10.0, "high": 10.2, "low": 9.8,
        "close": 10.1, "volume": 1000,
    }])
    with pytest.raises(ValueError, match="缺少历史行情"):
        filter_stock_pool_bars(bars, ["sh600000", "sz000001"])

def test_stock_pool_id_is_scoped_to_owner_when_provided():
    codes = ["sh600000", "sz000001"]
    assert stock_pool_id(codes, "user-a") != stock_pool_id(codes, "user-b")
    assert stock_pool_id(codes, "user-a") == stock_pool_id(list(reversed(codes)), "user-a")



def test_pool_recommendations_exclude_stale_last_bars(monkeypatch):
    import ashare.ml.stock_pool_pipeline as pipeline

    codes = ["sh600000", "sz000001"]
    model = {
        "model_version": "logistic-baseline-2",
        "horizon": 5,
        "universe_scope": "user_selected_stock_pool",
        "stock_pool": codes,
        "owner_id": None,
        "stock_pool_id": stock_pool_id(codes),
    }
    bars = pd.DataFrame([
        {
            "code": "sh600000", "trade_date": pd.Timestamp("2024-05-02"),
            "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
            "volume": 1000.0,
        },
        {
            "code": "sz000001", "trade_date": pd.Timestamp("2024-05-01"),
            "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
            "volume": 1000.0,
        },
    ])
    monkeypatch.setattr(pipeline, "predict_candidates", lambda *args, **kwargs: [
        {"code": "sh600000", "trade_date": "2024-05-02", "up_probability": 0.8},
        {"code": "sz000001", "trade_date": "2024-05-01", "up_probability": 0.9},
    ])
    result = pipeline.recommend_stock_pool(bars, model, limit=10)
    assert [item["code"] for item in result] == ["sh600000"]


def test_pipeline_fingerprint_is_deterministic_and_parameter_scoped():
    baseline = stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=1000)
    assert len(baseline) == 64
    assert baseline == stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=1000)
    assert baseline != stock_pool_pipeline_fingerprint(horizon=10, minimum_samples=1000)
    assert baseline != stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=1200)
