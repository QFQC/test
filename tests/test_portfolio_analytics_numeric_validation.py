from datetime import date

import pytest

from ashare.backtest.portfolio_analytics import (
    build_daily_risk_snapshot,
    build_trade_attribution,
)


def lookup(code, day):
    return "银行"


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), float("-inf"), -1.0, "bad"])
def test_daily_risk_snapshot_rejects_invalid_equity_and_cash(bad):
    for field in ("equity", "cash"):
        with pytest.raises(ValueError):
            build_daily_risk_snapshot(date(2026, 12, 18), {"equity": 1000.0, "cash": 500.0} | {field: bad}, [], lookup)


def test_daily_risk_snapshot_rejects_zero_equity():
    with pytest.raises(ValueError, match="权益"):
        build_daily_risk_snapshot(date(2026, 12, 18), {"equity": 0.0, "cash": 0.0}, [], lookup)


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), -1.0, "bad"])
def test_daily_risk_snapshot_rejects_invalid_market_value(bad):
    with pytest.raises(ValueError, match="持仓市值"):
        build_daily_risk_snapshot(
            date(2026, 12, 18), {"equity": 1000.0, "cash": 500.0},
            [{"code": "sh600000", "market_value": bad}], lookup,
        )


def test_daily_risk_snapshot_rejects_market_value_sum_overflow():
    with pytest.raises(ValueError, match="有限数值范围"):
        build_daily_risk_snapshot(
            date(2026, 12, 18), {"equity": 1e308, "cash": 0.0},
            [{"code": "sh600000", "market_value": 1e308},
             {"code": "sz000001", "market_value": 1e308}], lookup,
        )


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), "bad"])
def test_trade_attribution_rejects_invalid_realized_pnl(bad):
    with pytest.raises(ValueError, match="盈亏"):
        build_trade_attribution(
            [{"code": "sh600000", "sell_date": "2026-12-18", "pnl": bad, "cost_basis": 100.0}], lookup,
        )


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), -1.0, "bad"])
def test_trade_attribution_rejects_invalid_cost_basis(bad):
    with pytest.raises(ValueError, match="成本基础"):
        build_trade_attribution(
            [{"code": "sh600000", "sell_date": "2026-12-18", "pnl": 10.0, "cost_basis": bad}], lookup,
        )


def test_trade_attribution_rejects_accumulated_pnl_overflow():
    trades = [
        {"code": "sh600000", "sell_date": "2026-12-18", "pnl": 1e308, "cost_basis": 1.0},
        {"code": "sh600001", "sell_date": "2026-12-18", "pnl": 1e308, "cost_basis": 1.0},
    ]
    with pytest.raises(ValueError, match="累计值"):
        build_trade_attribution(trades, lookup)


@pytest.mark.parametrize("bad", [False, "0.5"])
def test_daily_risk_snapshot_rejects_boolean_and_string_equity(bad):
    with pytest.raises(ValueError, match="组合权益"):
        build_daily_risk_snapshot(
            date(2026, 12, 18), {"equity": bad, "cash": 0.0}, [], lookup,
        )


def test_daily_risk_snapshot_rejects_derived_weight_overflow():
    with pytest.raises(ValueError, match="有限数值范围"):
        build_daily_risk_snapshot(
            date(2026, 12, 18), {"equity": 1e-308, "cash": 1e308}, [], lookup,
        )


def test_trade_attribution_rejects_boolean_cost_basis_even_when_false():
    with pytest.raises(ValueError, match="成本基础"):
        build_trade_attribution(
            [{"code": "sh600000", "sell_date": "2026-12-18", "pnl": 10.0, "cost_basis": False}], lookup,
        )
