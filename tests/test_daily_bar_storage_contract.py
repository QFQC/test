from datetime import date

import pandas as pd
from sqlalchemy import inspect, select

from ashare.data.storage import upsert_daily_bars
from ashare.database import DailyBar, SessionLocal, engine


def _frame(close=10.2):
    return pd.DataFrame([{
        "code": "sh600000",
        "trade_date": date(2026, 12, 16),
        "open": 10.0,
        "high": max(10.5, close + 0.2),
        "low": 9.8,
        "close": close,
        "volume": 10000.0,
        "amount": close * 10000,
        "source": "baostock",
        "adjust_type": "qfq",
    }])


def test_daily_bar_model_declares_upsert_identity_constraint():
    constraints = inspect(engine).get_unique_constraints("daily_bars")
    columns = {
        tuple(item["column_names"])
        for item in constraints
    }
    assert ("code", "trade_date", "adjust_type", "source") in columns


def test_daily_bar_upsert_inserts_then_updates_existing_identity():
    session = SessionLocal()
    try:
        with session.begin():
            first = upsert_daily_bars(_frame(close=10.2), session=session)
        assert first == {"processed": 1, "inserted": 1, "updated": 0}

        with session.begin():
            second = upsert_daily_bars(_frame(close=10.8), session=session)
        assert second == {"processed": 1, "inserted": 0, "updated": 1}

        row = session.execute(
            select(DailyBar).where(
                DailyBar.code == "sh600000",
                DailyBar.trade_date == date(2026, 12, 16),
                DailyBar.source == "baostock",
                DailyBar.adjust_type == "qfq",
            )
        ).scalar_one()
        assert row.close == 10.8
        assert session.query(DailyBar).count() == 1
    finally:
        session.close()


def test_daily_bar_upsert_respects_callers_transaction_rollback():
    session = SessionLocal()
    try:
        try:
            with session.begin():
                upsert_daily_bars(_frame(), session=session)
                raise RuntimeError("force rollback")
        except RuntimeError as exc:
            assert str(exc) == "force rollback"

        assert session.query(DailyBar).count() == 0
    finally:
        session.close()
