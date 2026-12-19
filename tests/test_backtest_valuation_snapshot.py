from datetime import date, timedelta

import pandas as pd

from ashare.backtest.data_loader import load_backtest_data
from ashare.backtest.engine import _decorate_execution_bars
from ashare.database import DailyBar, DataQuality, SessionLocal


def _daily_bar(trade_date, adjust_type, close, pe_ttm=None, is_st=None):
    return DailyBar(
        code="sh600000",
        trade_date=trade_date,
        open=close,
        high=close + 0.2,
        low=close - 0.2,
        close=close,
        volume=1000,
        amount=close * 1000,
        pe_ttm=pe_ttm,
        pb_mrq=1.5 if pe_ttm is not None else None,
        ps_ttm=2.0 if pe_ttm is not None else None,
        pcf_ncf_ttm=0.5 if pe_ttm is not None else None,
        is_st=is_st,
        source="baostock",
        adjust_type=adjust_type,
    )


def test_backtest_loader_joins_point_in_time_valuation_to_adjusted_bars():
    trade_date = date(2026, 12, 16)
    session = SessionLocal()
    try:
        session.add(_daily_bar(trade_date, "qfq", 12.5))
        session.add(_daily_bar(trade_date, "none", 10.5, pe_ttm=8.2, is_st=1))
        session.add_all([
            DataQuality(code="sh600000", trade_date=trade_date,
                        source="baostock", adjust_type=adjust_type,
                        quality_status="passed")
            for adjust_type in ("qfq", "none")
        ])
        session.commit()
    finally:
        session.close()

    frame = load_backtest_data(
        trade_date,
        trade_date,
        ["sh600000"],
        source="baostock",
        adjust_type="qfq",
    )

    assert len(frame) == 1
    assert frame.loc[0, "close"] == 12.5
    assert frame.loc[0, "pe_ttm"] == 8.2
    assert frame.loc[0, "is_st"] == 1


def test_backtest_price_limit_uses_daily_st_snapshot_when_no_status_csv():
    start = date(2026, 12, 1)
    rows = []
    for offset in range(6):
        day = start + timedelta(days=offset)
        rows.append({
            "code": "sh600000",
            "trade_date": pd.Timestamp(day),
            "open": 10.0,
            "high": 10.2,
            "low": 9.8,
            "close": 10.0,
            "is_st": 1 if offset == 5 else 0,
        })
    frame = pd.DataFrame(rows)
    metadata = {
        "sh600000": {
            "board": "主板",
            "listing_date": date(2020, 1, 1),
        }
    }

    decorated = _decorate_execution_bars(
        frame,
        metadata,
        status_data=None,
        price_limit_data=None,
        limit_rule_data=None,
    )

    last_day = (start + timedelta(days=5))
    assert decorated[last_day]["sh600000"]["upper_limit"] == 10.5
    assert decorated[last_day]["sh600000"]["lower_limit"] == 9.5



def test_backtest_loader_rejects_non_finite_valuation_snapshot_values():
    trade_date = date(2026, 12, 16)
    session = SessionLocal()
    try:
        session.add(_daily_bar(
            trade_date, "none", 10.5, pe_ttm=float("inf"), is_st=0
        ))
        session.add(DataQuality(
            code="sh600000", trade_date=trade_date,
            source="baostock", adjust_type="none", quality_status="passed",
        ))
        session.commit()
    finally:
        session.close()

    import pytest

    with pytest.raises(ValueError, match="无穷值"):
        load_backtest_data(
            trade_date,
            trade_date,
            ["sh600000"],
            source="baostock",
            adjust_type="none",
        )



def test_backtest_marks_tradestatus_zero_as_suspended_without_status_csv():
    trade_date = pd.Timestamp("2026-12-16")
    frame = pd.DataFrame([{
        "code": "sh600000",
        "trade_date": trade_date,
        "open": 10.0,
        "high": 10.2,
        "low": 9.8,
        "close": 10.0,
        "volume": 0,
        "tradestatus": 0,
        "is_st": 0,
    }])

    decorated = _decorate_execution_bars(
        frame,
        {"sh600000": {"board": "主板", "listing_date": date(2020, 1, 1)}},
        status_data=None,
        price_limit_data=None,
        limit_rule_data=None,
    )

    assert decorated[trade_date.date()]["sh600000"]["security_status"] == "suspended"
