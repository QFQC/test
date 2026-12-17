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


@pytest.mark.parametrize("field,value", [
    ("initial_cash", True), ("initial_cash", "100000"),
    ("initial_cash", float("nan")), ("initial_cash", float("inf")),
    ("max_position", False), ("max_single_weight", "0.1"),
    ("max_industry_weight", float("nan")),
    ("risk_budget_per_position", float("inf")),
    ("commission_rate", True), ("min_commission", float("nan")),
    ("stamp_duty_rate", -0.1), ("transfer_fee_rate", "0.001"),
    ("slippage_rate", float("inf")), ("max_participation_rate", 0),
    ("stop_loss_pct", True), ("take_profit_pct", float("nan")),
    ("trailing_stop_pct", 1.0),
])
def test_backtest_config_rejects_invalid_numeric_values(field, value):
    with pytest.raises(ValueError):
        _config(**{field: value})


def test_backtest_config_normalizes_numeric_values_to_float():
    config = _config(
        initial_cash=100000, max_position=0.8, max_single_weight=0.1,
        max_industry_weight=0.4, risk_budget_per_position=0.02,
        commission_rate=0, min_commission=5, stamp_duty_rate=0.0005,
        transfer_fee_rate=0.00001, slippage_rate=0.001,
        max_participation_rate=0.1, stop_loss_pct=0.08,
    )
    for name in (
        "initial_cash", "max_position", "max_single_weight",
        "max_industry_weight", "risk_budget_per_position",
        "commission_rate", "min_commission", "stamp_duty_rate",
        "transfer_fee_rate", "slippage_rate", "max_participation_rate",
        "stop_loss_pct",
    ):
        assert isinstance(getattr(config, name), float)


@pytest.mark.parametrize("field,value", [
    ("codes", [None]), ("codes", [float("nan")]),
    ("stock_pool", [1]), ("stock_pool", [""]),
    ("signal_adjust_type", None), ("signal_adjust_type", 1),
    ("execution_adjust_type", None), ("execution_adjust_type", "RAW"),
])
def test_backtest_config_rejects_invalid_identity_and_adjustment_types(field, value):
    with pytest.raises(ValueError):
        _config(**{field: value})
