from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from ashare.backtest.models import BacktestError
from ashare.backtest.portfolio_analytics import (
    build_daily_risk_snapshot,
    build_trade_attribution,
    estimate_annualized_volatility,
    industry_on_day,
    load_industry_map,
    summarize_portfolio_risk,
)
from ashare.backtest.risk import target_quantities
from ashare.strategies.strategy_models import StrategySignal


DAY = date(2026, 1, 5)


def signal(code, weight=None, action="buy"):
    return StrategySignal(code=code, signal_date=DAY, action=action,
                          target_weight=weight)


def test_equal_weight_respects_stock_portfolio_industry_cash_and_lot_caps():
    signals = [signal("A", 0.20), signal("B", 0.20), signal("C", 0.20)]
    result = target_quantities(
        signals, equity=100_000, prices={"A": 10, "B": 10, "C": 10},
        cash=100_000, max_position=0.60, max_single_weight=0.25,
        lot_size=100, industry_by_code={"A": "银行", "B": "银行", "C": "医药"},
        max_industry_weight=0.30,
    )
    assert result == {"A": 2000, "B": 1000, "C": 2000}
    assert all(qty % 100 == 0 for qty in result.values())


def test_existing_portfolio_and_industry_exposure_reduce_available_budget():
    result = target_quantities(
        [signal("A", 0.20)], equity=100_000, prices={"A": 10},
        cash=100_000, max_position=0.80, max_single_weight=0.30,
        current_portfolio_exposure=0.70,
        industry_by_code={"A": "银行"},
        current_industry_exposure={"银行": 0.25},
        max_industry_weight=0.30,
    )
    assert result == {"A": 500}


def test_risk_budget_sizing_scales_weight_by_volatility():
    result = target_quantities(
        [signal("A"), signal("B")], equity=100_000,
        prices={"A": 10, "B": 10}, cash=100_000,
        max_position=0.80, max_single_weight=0.40,
        sizing_mode="risk_budget",
        volatility_by_code={"A": 0.10, "B": 0.20},
        risk_budget_per_position=0.04,
    )
    assert result["A"] == 4000
    assert result["B"] == 2000


def test_missing_or_zero_volatility_falls_back_to_equal_weight():
    result = target_quantities(
        [signal("A"), signal("B")], equity=100_000,
        prices={"A": 10, "B": 10}, cash=100_000,
        max_position=0.80, max_single_weight=0.40,
        sizing_mode="risk_budget", volatility_by_code={"A": 0.0},
    )
    assert result == {"A": 4000, "B": 4000}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"equity": float("nan")},
        {"equity": float("inf")},
        {"equity": True},
        {"cash": float("nan")},
        {"cash": True},
        {"max_position": float("inf")},
        {"max_position": True},
        {"max_single_weight": -0.1},
        {"max_single_weight": True},
        {"max_industry_weight": 1.1},
        {"max_industry_weight": True},
        {"current_portfolio_exposure": float("nan")},
        {"current_portfolio_exposure": True},
        {"risk_budget_per_position": 0},
        {"risk_budget_per_position": True},
        {"lot_size": True},
    ],
)
def test_position_sizing_rejects_invalid_portfolio_inputs(kwargs):
    base = dict(
        equity=100_000, cash=100_000, max_position=0.80,
        max_single_weight=0.20, max_industry_weight=0.50,
        current_portfolio_exposure=0.0, risk_budget_per_position=0.03,
        lot_size=100,
    )
    base.update(kwargs)
    with pytest.raises(ValueError):
        target_quantities(
            [signal("A")], prices={"A": 10}, **base,
        )


def test_position_sizing_rejects_duplicate_codes_and_invalid_market_inputs():
    with pytest.raises(ValueError, match="重复"):
        target_quantities(
            [signal("A", 0.1), signal("A", 0.2)], 100_000,
            {"A": 10}, 100_000,
        )
    with pytest.raises(ValueError, match="价格"):
        target_quantities([signal("A")], 100_000, {"A": float("nan")}, 100_000)
    with pytest.raises(ValueError, match="价格"):
        target_quantities([signal("A")], 100_000, {"A": True}, 100_000)
    with pytest.raises(ValueError, match="波动率"):
        target_quantities(
            [signal("A")], 100_000, {"A": 10}, 100_000,
            sizing_mode="risk_budget", volatility_by_code={"A": float("inf")},
        )
    with pytest.raises(ValueError, match="波动率"):
        target_quantities(
            [signal("A")], 100_000, {"A": 10}, 100_000,
            sizing_mode="risk_budget", volatility_by_code={"A": True},
        )
    with pytest.raises(ValueError, match="波动率"):
        target_quantities(
            [signal("A")], 100_000, {"A": 10}, 100_000,
            sizing_mode="risk_budget", volatility_by_code={"A": False},
        )


def test_daily_risk_snapshot_and_summary_are_consistent():
    snapshot = build_daily_risk_snapshot(
        DAY,
        {"equity": 100_000, "cash": 40_000},
        [
            {"code": "A", "market_value": 40_000},
            {"code": "B", "market_value": 20_000},
        ],
        lambda code, day: "银行" if code == "A" else "医药",
    )
    assert snapshot["cash_weight"] == pytest.approx(0.40)
    assert snapshot["gross_exposure"] == pytest.approx(0.60)
    assert snapshot["top1_stock_weight"] == pytest.approx(0.40)
    assert snapshot["top5_stock_weight"] == pytest.approx(0.60)
    assert snapshot["industry_hhi"] == pytest.approx(0.20)
    summary = summarize_portfolio_risk([snapshot])
    assert summary["peak_gross_exposure"] == pytest.approx(0.60)
    assert summary["peak_industry_weight"] == pytest.approx(0.40)


def test_industry_map_uses_effective_dates_and_rejects_overlaps(tmp_path):
    path = tmp_path / "industry.csv"
    pd.DataFrame([
        {"code": "A", "industry": "银行", "effective_from": "2025-01-01",
         "effective_to": "2025-12-31"},
        {"code": "A", "industry": "金融", "effective_from": "2026-01-01",
         "effective_to": "2026-12-31"},
    ]).to_csv(path, index=False)
    frame = load_industry_map(path, ["A"], date(2025, 1, 1), date(2026, 12, 31))
    assert industry_on_day(frame, "A", date(2025, 6, 1)) == "银行"
    assert industry_on_day(frame, "A", date(2026, 6, 1)) == "金融"
    assert industry_on_day(frame, "A", date(2027, 1, 1)) == "未分类"

    pd.DataFrame([
        {"code": "A", "industry": "银行", "effective_from": "2025-01-01",
         "effective_to": "2025-06-30"},
        {"code": "A", "industry": "金融", "effective_from": "2025-06-30",
         "effective_to": "2025-12-31"},
    ]).to_csv(path, index=False)
    with pytest.raises(BacktestError, match="重叠"):
        load_industry_map(path, ["A"], date(2025, 1, 1), date(2025, 12, 31))


def test_static_industry_map_is_marked_and_trade_attribution_is_grouped(tmp_path):
    path = tmp_path / "industry.csv"
    pd.DataFrame([{"code": "A", "industry": "银行"}]).to_csv(path, index=False)
    frame = load_industry_map(path, ["A"], date(2025, 1, 1), date(2026, 12, 31))
    assert frame.attrs["static_mapping"] is True

    trades = [
        {"code": "A", "sell_date": "2026-01-05", "pnl": 100, "cost_basis": 1000},
        {"code": "B", "sell_date": "2026-01-05", "pnl": -50, "cost_basis": 500},
    ]
    rows = build_trade_attribution(
        trades, lambda code, day: "银行" if code == "A" else "未分类",
    )
    assert rows[0]["industry"] == "银行"
    assert rows[0]["realized_return_on_cost"] == pytest.approx(0.10)
    assert rows[1]["win_rate"] == 0.0


def test_volatility_estimation_uses_only_valid_recent_returns():
    history = pd.DataFrame({
        "code": ["A"] * 12,
        "trade_date": pd.date_range("2026-01-01", periods=12),
        "close": [10, 10.2, 10.1, 10.4, 10.3, 10.6, 10.5, 10.8, 10.7, 11, 10.9, 11.2],
    })
    result = estimate_annualized_volatility(history, lookback=10)
    assert "A" in result
    assert result["A"] > 0


@pytest.mark.parametrize(
    "field,bad",
    [
        ("gross_exposure", True), ("gross_exposure", float("nan")),
        ("gross_exposure", float("inf")), ("gross_exposure", -0.1),
        ("max_industry_weight", False), ("max_industry_weight", float("nan")),
        ("max_industry_weight", float("inf")), ("max_industry_weight", -0.1),
        ("cash_weight", True), ("cash_weight", float("nan")),
        ("cash_weight", float("inf")), ("cash_weight", -0.1),
    ],
)
def test_portfolio_risk_summary_rejects_corrupt_snapshot_values(field, bad):
    snapshot = {
        "gross_exposure": 0.5,
        "max_industry_weight": 0.3,
        "cash_weight": 0.2,
    }
    snapshot[field] = bad
    with pytest.raises(ValueError):
        summarize_portfolio_risk([snapshot])


def test_portfolio_risk_summary_rejects_non_mapping_snapshot():
    with pytest.raises(ValueError, match="字典"):
        summarize_portfolio_risk([None])


def test_portfolio_risk_summary_accepts_missing_cash_weight_as_unavailable():
    summary = summarize_portfolio_risk([{
        "gross_exposure": 0.5, "max_industry_weight": 0.3,
        "cash_weight": None,
    }])
    assert summary["average_cash_weight"] == 0.0



def test_position_sizing_rejects_unrepresentable_share_quantity():
    with pytest.raises(ValueError, match="可买数量"):
        target_quantities(
            [signal("A")], equity=1e308, prices={"A": 1e-308},
            cash=1e308, max_position=1.0, max_single_weight=1.0,
            lot_size=1,
        )


def test_position_sizing_never_rounds_up_beyond_cash_budget():
    # The target is microscopically below one lot; floating tolerance must not
    # turn it into an unaffordable lot.
    result = target_quantities(
        [signal("A", 0.1)], equity=1000.0,
        prices={"A": 10.0}, cash=999.999999999999,
        max_position=0.1, max_single_weight=0.1,
        lot_size=10,
    )
    assert result == {}
