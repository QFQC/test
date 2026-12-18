from datetime import date

import pandas as pd
import pytest
from sqlalchemy import select

from ashare.data.valuation_snapshot_service import (
    sync_daily_valuation_snapshot,
)
from ashare.database import DailyBar, SessionLocal


def _snapshot(pe_ttm=10.5):
    return pd.DataFrame([
        {
            "code": "sh.600000",
            "trade_date": date(2026, 12, 16),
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
            "pe_ttm": pe_ttm,
            "pb_mrq": 1.5,
            "ps_ttm": 2.0,
            "pcf_ncf_ttm": 0.5,
            "is_st": 0,
            "source": "baostock",
            "adjust_type": "none",
        },
    ])


def test_valuation_snapshot_upsert_is_idempotent_and_preserves_point_in_time_values():
    session = SessionLocal()
    try:
        with session.begin():
            first = sync_daily_valuation_snapshot(
                _snapshot(), "2026-12-16", session=session
            )
        with session.begin():
            second = sync_daily_valuation_snapshot(
                _snapshot(pe_ttm=11.25), "2026-12-16", session=session
            )

        assert first == {"processed": 1, "inserted": 1, "updated": 0}
        assert second == {"processed": 1, "inserted": 0, "updated": 1}

        rows = session.execute(
            select(DailyBar).where(
                DailyBar.code == "sh600000",
                DailyBar.trade_date == date(2026, 12, 16),
                DailyBar.source == "baostock",
                DailyBar.adjust_type == "none",
            )
        ).scalars().all()
        assert len(rows) == 1
        assert rows[0].pe_ttm == 11.25
        assert rows[0].pb_mrq == 1.5
        assert rows[0].is_st == 0
    finally:
        session.close()


def test_valuation_snapshot_rejects_mixed_trade_dates():
    frame = _snapshot()
    frame.loc[0, "trade_date"] = date(2026, 12, 15)

    with pytest.raises(ValueError, match="请求日期不一致"):
        sync_daily_valuation_snapshot(frame, "2026-12-16")


def test_valuation_snapshot_rejects_duplicate_codes():
    frame = pd.concat([_snapshot(), _snapshot()], ignore_index=True)

    with pytest.raises(ValueError, match="重复股票代码"):
        sync_daily_valuation_snapshot(frame, "2026-12-16")


def test_valuation_snapshot_rejects_empty_valuation_metrics():
    frame = _snapshot()
    frame[["pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm"]] = None

    with pytest.raises(ValueError, match="没有任何可用估值指标"):
        sync_daily_valuation_snapshot(frame, "2026-12-16")



@pytest.mark.parametrize("field", ["source", "adjust_type"])
def test_valuation_snapshot_rejects_null_identity_fields(field):
    frame = pd.concat([_snapshot(), _snapshot()], ignore_index=True)
    frame.loc[1, field] = None

    with pytest.raises(ValueError, match="每条记录"):
        sync_daily_valuation_snapshot(frame, "2026-12-16")


@pytest.mark.parametrize(
    ("field", "value"),
    [("source", "other-provider"), ("adjust_type", "qfq")],
)
def test_valuation_snapshot_rejects_mixed_identity_fields(field, value):
    frame = pd.concat([_snapshot(), _snapshot()], ignore_index=True)
    frame.loc[1, field] = value

    with pytest.raises(ValueError, match="每条记录"):
        sync_daily_valuation_snapshot(frame, "2026-12-16")
