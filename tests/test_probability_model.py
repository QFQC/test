import pandas as pd
import pytest

from ashare.ml.probability_model import _feature_frame, train_probability_model


def test_feature_frame_defines_forward_positive_return():
    rows = []
    for code in ("000001", "000002"):
        for day in range(90):
            close = 10.0 + day * 0.02
            rows.append({
                "code": code, "trade_date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=day),
                "open": close, "high": close * 1.01, "low": close * 0.99,
                "close": close, "volume": 100000 + day * 100,
                "turn": 1.2, "pe_ttm": 15.0, "pb_mrq": 1.5,
            })
    frame = _feature_frame(pd.DataFrame(rows), horizon=5)
    assert frame.loc[frame["target_date"].notna(), "target"].eq(1).all()
    assert frame["target_date"].isna().sum() == 10


def test_training_rejects_insufficient_history():
    rows = []
    for day in range(90):
        close = 10.0 + day * 0.02
        rows.append({
            "code": "000001",
            "trade_date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=day),
            "open": close, "high": close * 1.01, "low": close * 0.99,
            "close": close, "volume": 100000 + day * 100,
            "turn": 1.2, "pe_ttm": 15.0, "pb_mrq": 1.5,
        })
    with pytest.raises(ValueError, match="有效训练样本不足"):
        train_probability_model(pd.DataFrame(rows), horizon=5, minimum_samples=1000)

def test_platt_calibration_returns_finite_parameters():
    from ashare.ml.probability_model import _fit_platt_calibration
    logits = pd.Series(range(-60, 60), dtype=float).to_numpy() / 10
    labels = (logits > 0.2).astype(float)
    intercept, slope = _fit_platt_calibration(logits, labels)
    assert pd.notna(intercept)
    assert pd.notna(slope)
    assert abs(intercept) < 20
    assert abs(slope) < 20

def test_model_artifacts_are_separated_by_horizon(monkeypatch, tmp_path):
    from ashare.ml.api import _model_path

    monkeypatch.setenv("STOCK1_MODEL_DIR", str(tmp_path))
    assert _model_path(5) == tmp_path / "probability_5d.json"
    assert _model_path(20) == tmp_path / "probability_20d.json"
    assert _model_path() == tmp_path / "probability_latest.json"

def test_indicator_api_normalizes_six_digit_a_share_codes():
    from ashare.ml.api import _normalize_stock_code

    assert _normalize_stock_code("600000") == "sh600000"
    assert _normalize_stock_code("000001") == "sz000001"
    assert _normalize_stock_code("830799") == "bj830799"
    assert _normalize_stock_code("920002") == "bj920002"
