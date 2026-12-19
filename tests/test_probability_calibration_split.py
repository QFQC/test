import numpy as np
import pandas as pd

from ashare.ml.probability_model import predict_candidates, train_probability_model


def test_calibration_and_validation_metrics_use_separate_chronological_windows():
    rng = np.random.default_rng(17)
    rows = []
    dates = pd.bdate_range("2023-01-02", periods=180)
    for index in range(12):
        returns = rng.normal(0.0005, 0.02, size=len(dates))
        close = 12 * np.cumprod(1 + returns)
        for day, price in enumerate(close):
            rows.append({
                "code": f"sh.{600000 + index}",
                "trade_date": dates[day],
                "open": price * 0.999,
                "high": price * 1.015,
                "low": price * 0.985,
                "close": price,
                "volume": float(100000 + rng.integers(0, 20000)),
                "turn": 1.0 + float(rng.random()),
                "pe_ttm": 8.0 + float(rng.random() * 30),
                "pb_mrq": 0.8 + float(rng.random() * 3),
            })
    model = train_probability_model(pd.DataFrame(rows), horizon=5, minimum_samples=1000)
    assert model["calibration_period"] is not None
    assert model["calibration_period"][1] < model["validation_period"][0]
    assert model["calibration_target_end"] < model["validation_evaluation_start"]
    assert model["validation_evaluation_start"] == model["validation_period"][0]
    assert model["validation_metrics"]["samples"] < model["sample_counts"]["validation"]
    predictions = predict_candidates(pd.DataFrame(rows), model, limit=10)
    assert predictions
    assert predictions[0]["drivers"]
    assert len(predictions[0]["drivers"]) <= 3
