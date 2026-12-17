from datetime import date, datetime

import pytest

from ashare.backtest.models import BacktestConfig


def _config(**overrides):
    values = {
        "start_date": date(2025, 1, 1),
        "end_date": date(2025, 12, 31),
        "strategy_name": "short_ma_alignment",
    }
    values.update(overrides)
    return BacktestConfig(**values)


@pytest.mark.parametrize("field,value,message", [
    ("codes", [], "codes"),
    ("codes", ["sh600000", "sh600000"], "重复"),
    ("stock_pool", [], "stock_pool"),
    ("signal_adjust_type", "raw", "signal_adjust_type"),
    ("strategy_params", [], "strategy_params"),
    ("allow_adjusted_execution", 1, "布尔值"),
    ("source", "", "source"),
])
def test_backtest_config_rejects_invalid_inputs(field, value, message):
    with pytest.raises(ValueError, match=message):
        _config(**{field: value})


def test_backtest_config_normalizes_code_whitespace_and_datetime_boundaries():
    config = _config(
        start_date=datetime(2025, 1, 1, 15, 30),
        end_date=datetime(2025, 12, 31, 15, 30),
        codes=[" sh600000 ", " sz000001 "],
    )
    assert config.start_date == date(2025, 1, 1)
    assert config.end_date == date(2025, 12, 31)
    assert config.codes == ["sh600000", "sz000001"]
