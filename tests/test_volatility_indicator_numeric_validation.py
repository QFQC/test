import numpy as np
import pandas as pd
import pytest

from ashare.analysis.indicators.volatility import calculate_bollinger


def sample_ohlcv():
    return pd.DataFrame({
        "open": [10.0] * 25,
        "high": [11.0] * 25,
        "low": [9.0] * 25,
        "close": np.linspace(9.0, 11.0, 25),
        "volume": [1000.0] * 25,
    })


@pytest.mark.parametrize("bad", [True, False, float("nan"), float("inf"), float("-inf"), 0, -1, "2"])
def test_bollinger_rejects_invalid_num_std(bad):
    with pytest.raises(ValueError, match="num_std"):
        calculate_bollinger(sample_ohlcv(), num_std=bad)


def test_bollinger_accepts_finite_positive_num_std():
    result = calculate_bollinger(sample_ohlcv(), num_std=2.5)
    assert result["boll_upper"].notna().any()
    assert result["boll_lower"].notna().any()
