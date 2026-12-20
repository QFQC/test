import pandas as pd
import pytest

from ashare.ml.stock_pool_pipeline import (
    filter_stock_pool_bars,
    normalize_stock_pool,
    stock_pool_id,
    stock_pool_pipeline_fingerprint,
    rolling_training_history,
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


def test_rolling_training_history_enforces_full_asof_window_and_excludes_future():
    from datetime import date
    bars = pd.DataFrame({
        "code": ["sh600000"] * 300,
        "trade_date": pd.date_range("2024-01-01", periods=300, freq="D"),
        "close": [10.0] * 300,
    })
    as_of = date(2024, 10, 26)
    window = rolling_training_history(bars, as_of)
    assert not window.empty
    assert pd.to_datetime(window["trade_date"]).max().date() == as_of
    assert (pd.to_datetime(window["trade_date"]) >= pd.Timestamp(as_of) - pd.Timedelta(days=240)).all()
    assert rolling_training_history(bars.iloc[-20:], as_of).empty

    future = pd.concat([bars, pd.DataFrame([{
        "code": "sh600000", "trade_date": pd.Timestamp("2024-10-27"), "close": 10.0,
    }])], ignore_index=True)
    with pytest.raises(ValueError, match="之后"):
        rolling_training_history(future, as_of)


def test_pipeline_fingerprint_binds_market_source_and_adjustment_contract():
    default = stock_pool_pipeline_fingerprint(horizon=5, minimum_samples=100)
    tushare = stock_pool_pipeline_fingerprint(
        horizon=5, minimum_samples=100, data_source="tushare", adjust_type="qfq",
    )
    hfq = stock_pool_pipeline_fingerprint(
        horizon=5, minimum_samples=100, data_source="baostock", adjust_type="hfq",
    )
    assert len({default, tushare, hfq}) == 3


def test_live_stock_pool_history_uses_same_quality_and_pit_fundamental_loader(monkeypatch):
    import pandas as pd
    from datetime import datetime
    from ashare.ml import api

    today = datetime(2026, 12, 20)
    seen = {}
    bars = pd.DataFrame({
        "code": ["sh600000", "sh600000"],
        "trade_date": [pd.Timestamp("2026-04-24"), pd.Timestamp("2026-12-20")],
        "close": [10.0, 11.0],
        "roe": [0.12, 0.13],
        "source": ["baostock", "baostock"],
        "adjust_type": ["qfq", "qfq"],
    })

    monkeypatch.setattr(api, "now_shanghai_naive", lambda: today)

    def fake_load(start_date, end_date, codes, **kwargs):
        seen.update({
            "start_date": start_date,
            "end_date": end_date,
            "codes": codes,
            **kwargs,
        })
        return bars.copy()

    monkeypatch.setattr(
        "ashare.backtest.data_loader.load_backtest_data", fake_load,
    )
    monkeypatch.setattr(
        api, "rolling_training_history",
        lambda frame, as_of: frame.copy(),
    )

    history, latest_date = api._load_recent_verified_stock_pool_bars(
        ["sh600000"], "baostock", "qfq",
    )

    assert seen["include_fundamentals"] is True
    assert seen["source"] == "baostock"
    assert seen["adjust_type"] == "qfq"
    assert seen["codes"] == ["sh600000"]
    assert latest_date == today.date()
    assert "roe" in history.columns
