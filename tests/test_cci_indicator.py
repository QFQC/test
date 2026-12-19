import numpy as np
import pandas as pd
import pytest

from ashare.analysis.indicator_service import calculate_indicator, list_indicators


def _bars():
    close = np.array([10 + i * 0.3 + (i % 4) * 0.1 for i in range(40)], dtype=float)
    return pd.DataFrame({
        "code": ["sh.600000"] * len(close),
        "trade_date": pd.date_range("2024-01-01", periods=len(close), freq="B"),
        "open": close - 0.05,
        "high": close + 0.3,
        "low": close - 0.3,
        "close": close,
        "volume": np.full(len(close), 100000.0),
    })


def test_cci_is_registered_and_calculates_finite_values():
    bars = _bars()
    result = calculate_indicator(bars, "cci", period=20)
    assert "cci_20" in result
    assert result["cci_20"].iloc[:19].isna().all()
    assert np.isfinite(result["cci_20"].iloc[19:]).all()
    assert any(item.get("name") == "cci" for item in list_indicators())


def test_cci_rejects_non_positive_constant():
    with pytest.raises(ValueError, match="constant"):
        calculate_indicator(_bars(), "cci", constant=0)
