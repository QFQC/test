import pandas as pd

from ashare.ml.probability_model import FEATURES, _feature_frame


def test_feature_frame_includes_available_financial_quality_and_growth_inputs():
    bars = pd.DataFrame([
        {
            "code": "sh600000",
            "trade_date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=day),
            "open": 10.0 + day * 0.01,
            "high": 10.2 + day * 0.01,
            "low": 9.8 + day * 0.01,
            "close": 10.0 + day * 0.01,
            "volume": 100_000 + day,
            "roe": 12.0,
            "debt_to_assets": 45.0,
            "revenue_growth": 8.0,
            "profit_growth": 10.0,
            "gross_margin": 30.0,
            "current_ratio": 1.5,
            "quick_ratio": 1.1,
            "operating_cashflow_to_revenue": 0.12,
            "eps": 1.2,
            "bps": 8.5,
        }
        for day in range(90)
    ])
    frame = _feature_frame(bars, horizon=5)
    expected = {
        "roe", "debt_to_assets", "revenue_growth", "profit_growth",
        "gross_margin", "current_ratio", "quick_ratio",
        "operating_cashflow_to_revenue", "log_eps", "log_bps",
    }
    assert expected.issubset(set(FEATURES))
    assert expected.issubset(set(frame.columns))
    assert frame["roe"].dropna().eq(12.0).all()
    assert frame["debt_to_assets"].dropna().eq(45.0).all()
