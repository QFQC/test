from datetime import date

import numpy as np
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


@pytest.mark.parametrize("bad_lookback", [True, False, 0, -1, 2.5, "20"])
def test_annualized_volatility_rejects_invalid_lookback(bad_lookback):
    import pandas as pd

    from ashare.backtest.portfolio_analytics import estimate_annualized_volatility

    history = pd.DataFrame({
        "code": ["sh600000"] * 12,
        "trade_date": pd.date_range("2026-01-01", periods=12, freq="D"),
        "close": [10.0 + index for index in range(12)],
    })
    with pytest.raises(ValueError, match="lookback"):
        estimate_annualized_volatility(history, lookback=bad_lookback)


def test_annualized_volatility_accepts_positive_integer_lookback():
    import pandas as pd

    from ashare.backtest.portfolio_analytics import estimate_annualized_volatility

    history = pd.DataFrame({
        "code": ["sh600000"] * 12,
        "trade_date": pd.date_range("2026-01-01", periods=12, freq="D"),
        "close": [10.0 + index for index in range(12)],
    })
    result = estimate_annualized_volatility(history, lookback=10)
    assert "sh600000" in result


@pytest.mark.parametrize("bad_close", [True, False, np.bool_(True), np.bool_(False), 0.0, -1.0, float("nan"), float("inf"), "bad"])
def test_annualized_volatility_rejects_invalid_observed_closes(bad_close):
    import pandas as pd

    from ashare.backtest.portfolio_analytics import estimate_annualized_volatility

    closes = [10.0 + index for index in range(12)]
    closes[5] = bad_close
    history = pd.DataFrame({
        "code": ["sh600000"] * 12,
        "trade_date": pd.date_range("2026-01-01", periods=12, freq="D"),
        "close": pd.Series(closes, dtype=object),
    })
    with pytest.raises(ValueError, match="收盘价"):
        estimate_annualized_volatility(history, lookback=10)


def test_annualized_volatility_does_not_forward_fill_missing_close():
    import pandas as pd

    from ashare.backtest.portfolio_analytics import estimate_annualized_volatility

    history = pd.DataFrame({
        "code": ["sh600000"] * 12,
        "trade_date": pd.date_range("2026-01-01", periods=12, freq="D"),
        "close": [10.0, 10.2, 10.1, 10.4, 10.3, None, 10.5, 10.8, 10.7, 11, 10.9, 11.2],
    })
    result = estimate_annualized_volatility(history, lookback=10)
    assert "sh600000" in result


def test_annualized_volatility_rejects_duplicate_trade_dates():
    import pandas as pd

    from ashare.backtest.portfolio_analytics import estimate_annualized_volatility

    dates = list(pd.date_range("2026-01-01", periods=12, freq="D"))
    dates[-1] = dates[-2]
    history = pd.DataFrame({
        "code": ["sh600000"] * 12, "trade_date": dates,
        "close": [10.0 + index for index in range(12)],
    })
    with pytest.raises(ValueError, match="重复交易日期"):
        estimate_annualized_volatility(history, lookback=10)


def test_daily_risk_snapshot_rejects_top_concentration_sum_overflow():
    with pytest.raises(ValueError, match="有限数值范围"):
        build_daily_risk_snapshot(
            date(2026, 12, 18), {"equity": 1e-308, "cash": 0.0},
            [{"code": f"sh60000{index}", "market_value": 1.0} for index in range(6)],
            lookup,
        )
