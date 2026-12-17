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


def test_documented_backtest_example_loads_without_database_initialization():
    from pathlib import Path
    from ashare.backtest.config_loader import load_backtest_config

    project_root = Path(__file__).resolve().parents[1]
    config = load_backtest_config(
        project_root / "config" / "backtest.example.yaml"
    )
    assert config.strategy_name == "short_ma_alignment"
    assert config.execution_adjust_type == "none"
    assert config.allow_adjusted_execution is False


def test_corporate_action_strict_is_opt_in_and_requires_a_source_path():
    assert _config().corporate_action_strict is False

    with pytest.raises(ValueError, match="corporate_actions_path"):
        _config(corporate_action_strict=True)

    strict = _config(
        corporate_action_strict=True,
        corporate_actions_path="data/corporate_actions.csv",
    )
    assert strict.corporate_action_strict is True


def test_backtest_cli_defaults_to_the_documented_backtest_config():
    from ashare.backtest.cli import build_parser

    args = build_parser().parse_args([])
    assert args.config == "config/backtest.example.yaml"


def test_optimizer_cli_defaults_to_the_documented_backtest_config():
    import run_backtest_optimization as optimizer_cli

    args = optimizer_cli.build_parser().parse_args(["--search-space", "space.json"])
    assert args.config == "config/backtest.example.yaml"
