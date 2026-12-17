from datetime import date

import pandas as pd
import pytest

from ashare.backtest.engine import _load_factor_data
from ashare.backtest.models import BacktestError


def _factor_row(**overrides):
    row = {
        "code": "sh600000",
        "trade_date": "2026-12-14",
        "composite_score": 0.75,
        "factor_count": 5,
        "factor_coverage": 0.8,
    }
    row.update(overrides)
    return row


def _load(tmp_path, row):
    path = tmp_path / "factors.csv"
    pd.DataFrame([row]).to_csv(path, index=False)
    return _load_factor_data(
        path, ["sh600000"], date(2026, 12, 1), date(2026, 12, 31),
        "mid_multi_factor",
    )


def test_factor_snapshot_accepts_valid_numeric_fields(tmp_path):
    frame = _load(tmp_path, _factor_row())
    assert frame.loc[0, "factor_count"] == 5
    assert frame.loc[0, "factor_coverage"] == 0.8


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("composite_score", "not-a-number", "非数值内容"),
        ("composite_score", float("inf"), "Infinity"),
        ("factor_count", 1.5, "非负整数"),
        ("factor_count", -1, "非负整数"),
        ("factor_coverage", 1.01, r"\[0, 1\]"),
        ("factor_coverage", -0.01, r"\[0, 1\]"),
    ],
)
def test_factor_snapshot_rejects_invalid_numeric_values(
    tmp_path, field, value, message
):
    with pytest.raises(BacktestError, match=message):
        _load(tmp_path, _factor_row(**{field: value}))
