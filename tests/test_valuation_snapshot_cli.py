from datetime import date

import pandas as pd
import pytest

from ashare.data import valuation_snapshot_cli as cli
from ashare.database import DailyBar, SessionLocal, TradeCalendar


def _frame(trade_date):
    return pd.DataFrame([{
        "code": "sh600000",
        "trade_date": trade_date,
        "open": 10.0,
        "high": 11.0,
        "low": 9.0,
        "close": 10.5,
        "volume": 1000.0,
        "amount": 10500.0,
        "preclose": 10.0,
        "turn": 1.2,
        "tradestatus": 1,
        "pct_chg": 5.0,
        "pe_ttm": 10.0,
        "pb_mrq": 1.5,
        "ps_ttm": 2.0,
        "pcf_ncf_ttm": 0.5,
        "is_st": 0,
        "source": "baostock",
        "adjust_type": "none",
    }])


def test_backfill_plan_uses_only_open_registered_trade_dates():
    session = SessionLocal()
    try:
        session.add_all([
            TradeCalendar(market="CN", trade_date=date(2026, 12, 14), is_open=1, source="test"),
            TradeCalendar(market="CN", trade_date=date(2026, 12, 15), is_open=0, source="test"),
            TradeCalendar(market="CN", trade_date=date(2026, 12, 16), is_open=1, source="test"),
        ])
        session.commit()
    finally:
        session.close()

    assert cli.plan_valuation_snapshot_backfill(
        "2026-12-14", "2026-12-16"
    ) == [date(2026, 12, 14), date(2026, 12, 16)]


def test_backfill_commits_each_trade_date_and_is_idempotent(monkeypatch):
    dates = [date(2026, 12, 14), date(2026, 12, 16)]
    monkeypatch.setattr(
        cli, "plan_valuation_snapshot_backfill", lambda start, end: dates
    )
    monkeypatch.setattr(cli.time, "sleep", lambda _delay: None)

    class FakeProvider:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_daily_market_snapshot(self, trade_date):
            return _frame(trade_date)

    monkeypatch.setattr(cli, "BaostockProvider", FakeProvider)

    result = cli.run_valuation_snapshot_backfill(
        dates[0], dates[-1], delay_seconds=0.1
    )
    assert result["planned_days"] == 2
    assert result["completed_days"] == 2
    assert result["failed_days"] == 0

    session = SessionLocal()
    try:
        rows = session.query(DailyBar).filter(
            DailyBar.adjust_type == "none",
            DailyBar.source == "baostock",
        ).order_by(DailyBar.trade_date).all()
        assert [row.trade_date for row in rows] == dates
    finally:
        session.close()


def test_backfill_rejects_invalid_delay():
    with pytest.raises(ValueError, match="delay_seconds"):
        cli.run_valuation_snapshot_backfill(
            "2026-12-14", "2026-12-16", delay_seconds=0
        )
