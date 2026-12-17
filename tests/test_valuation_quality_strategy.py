from datetime import date, timedelta

import pandas as pd
import pytest

from ashare.strategies.mid_valuation_quality import ValuationQualityStrategy
from ashare.strategies.strategy_context import StrategyContext
from ashare.strategies.strategy_registry import strategy_registry


def _market_data():
    start = date(2026, 9, 1)
    rows = []
    definitions = {
        "sh600000": (10.0, 0.2, 10.0, 1.0, 0),
        "sz000001": (20.0, 0.1, 30.0, 3.0, 0),
        "sh600001": (30.0, -0.05, 15.0, 2.0, 0),
        "sh600002": (12.0, 0.15, 8.0, 0.8, 1),
    }
    for code, (base, slope, pe, pb, is_st) in definitions.items():
        for index in range(70):
            close = base + slope * index
            rows.append({
                "code": code,
                "trade_date": start + timedelta(days=index),
                "open": close,
                "high": close + 0.2,
                "low": close - 0.2,
                "close": close,
                "volume": 10000.0,
                "amount": close * 10000,
                "pe_ttm": pe,
                "pb_mrq": pb,
                "is_st": is_st,
                "tradestatus": 1,
            })
    return pd.DataFrame(rows)


def test_valuation_quality_strategy_uses_point_in_time_ratios_and_trend():
    signal_date = date(2026, 11, 9)
    context = StrategyContext(
        signal_date=signal_date,
        execute_date=signal_date + timedelta(days=1),
        market_data=_market_data(),
    )

    signals = ValuationQualityStrategy().generate_signals(context)

    assert signals
    assert signals[0].code == "sh600000"
    assert all(signal.code != "sh600002" for signal in signals)
    assert all(signal.code != "sh600001" for signal in signals)
    assert signals[0].metadata["pe_ttm"] == 10.0


def test_valuation_quality_strategy_requires_point_in_time_snapshot_fields():
    context = StrategyContext(
        signal_date=date(2026, 11, 9),
        execute_date=date(2026, 11, 10),
        market_data=_market_data().drop(columns=["pe_ttm"]),
    )

    with pytest.raises(ValueError, match="点时估值"):
        ValuationQualityStrategy().generate_signals(context)


def test_valuation_quality_strategy_is_registered():
    assert strategy_registry.get("mid_valuation_quality") is not None



def test_valuation_quality_strategy_fails_when_snapshot_values_are_all_missing():
    market = _market_data()
    market[["pe_ttm", "pb_mrq", "is_st"]] = None
    context = StrategyContext(
        signal_date=date(2026, 11, 9),
        execute_date=date(2026, 11, 10),
        market_data=market,
    )

    with pytest.raises(ValueError, match="没有可用的点时估值"):
        ValuationQualityStrategy().generate_signals(context)
