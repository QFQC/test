from datetime import date

import pandas as pd
import pytest

from ashare.strategies.strategy_context import StrategyContext
from ashare.strategies.strategy_utils import prepare_market_data


SIGNAL_DATE = date(2026, 12, 16)


def test_market_snapshot_excludes_future_trade_dates():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A", "A"],
            "trade_date": ["2026-12-16", "2026-12-17"],
            "close": [10.0, 99.0],
        }),
    )
    snapshot = context.get_market_snapshot()
    assert snapshot["close"].tolist() == [10.0]


def test_factor_snapshot_excludes_future_publications():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "close": [10.0],
        }),
        factor_data=pd.DataFrame({
            "code": ["A", "B"],
            "trade_date": ["2026-12-16", "2026-12-16"],
            "report_publish_date": ["2026-12-15", "2026-12-17"],
            "roe": [12.0, 99.0],
        }),
    )
    snapshot = context.get_factor_snapshot()
    assert snapshot["code"].tolist() == ["A"]
    assert snapshot["roe"].tolist() == [12.0]


def test_fundamental_factor_snapshot_requires_publication_date():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "close": [10.0],
        }),
        factor_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "roe": [12.0],
        }),
    )
    with pytest.raises(ValueError, match="report_publish_date"):
        context.get_factor_snapshot()


def test_factor_snapshot_rejects_invalid_publication_dates():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "close": [10.0],
        }),
        factor_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "report_publish_date": ["not-a-date"],
            "roe": [12.0],
        }),
    )
    with pytest.raises(ValueError, match="无效 report_publish_date"):
        context.get_factor_snapshot()

def test_factor_snapshot_excludes_same_day_publication_without_timestamp():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "close": [10.0],
        }),
        factor_data=pd.DataFrame({
            "code": ["A", "B"],
            "trade_date": ["2026-12-16", "2026-12-16"],
            "report_publish_date": ["2026-12-15", "2026-12-16"],
            "roe": [12.0, 99.0],
        }),
    )
    snapshot = context.get_factor_snapshot()
    assert snapshot["code"].tolist() == ["A"]
    assert snapshot["roe"].tolist() == [12.0]




def test_strategy_market_preparation_excludes_symbols_with_stale_latest_bars():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A", "A", "B"],
            "trade_date": ["2026-12-15", "2026-12-16", "2026-12-15"],
            "open": [9.0, 10.0, 20.0],
            "high": [10.0, 11.0, 21.0],
            "low": [8.0, 9.0, 19.0],
            "close": [9.5, 10.5, 20.5],
            "volume": [100, 100, 200],
        }),
    )

    prepared = prepare_market_data(context)

    assert prepared["code"].unique().tolist() == ["A"]
    assert prepared["trade_date"].dt.date.tolist() == [
        date(2026, 12, 15),
        date(2026, 12, 16),
    ]


def test_strategy_market_preparation_fails_when_all_symbols_are_stale():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-15"],
            "open": [9.0],
            "high": [10.0],
            "low": [8.0],
            "close": [9.5],
            "volume": [100],
        }),
    )

    with pytest.raises(ValueError, match="过期行情"):
        prepare_market_data(context)



def test_market_valuation_snapshot_does_not_require_report_publication_date():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "close": [10.0],
        }),
        factor_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "pe_ttm": [12.5],
            "pb_mrq": [1.2],
            "ps_ttm": [2.1],
            "pcf_ncf_ttm": [8.0],
            "is_st": [0],
        }),
    )

    snapshot = context.get_factor_snapshot()

    assert snapshot["pe_ttm"].tolist() == [12.5]


def test_fundamental_pe_ttm_still_requires_report_publication_date():
    context = StrategyContext(
        signal_date=SIGNAL_DATE,
        market_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "close": [10.0],
        }),
        factor_data=pd.DataFrame({
            "code": ["A"],
            "trade_date": ["2026-12-16"],
            "pe_ttm": [12.5],
        }),
    )

    with pytest.raises(ValueError, match="report_publish_date"):
        context.get_factor_snapshot()
