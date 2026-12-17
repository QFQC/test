from datetime import date

import pandas as pd
import pytest

from ashare.strategies.strategy_context import StrategyContext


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

