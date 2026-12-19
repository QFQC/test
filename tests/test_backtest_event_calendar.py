from datetime import date

import pandas as pd
import pytest

from ashare.backtest.event_calendar import validate_event_calendar_dates
from ashare.backtest.models import BacktestError


def test_event_calendar_accepts_events_on_exchange_sessions():
    calendar = [date(2026, 12, 14), date(2026, 12, 15)]
    actions = pd.DataFrame([{
        "code": "sh600000",
        "record_date": pd.Timestamp("2026-12-14"),
        "cash_pay_date": pd.Timestamp("2026-12-15"),
        "share_credit_date": pd.NaT,
        "share_ex_date": pd.NaT,
        "rights_pay_date": pd.NaT,
        "rights_credit_date": pd.NaT,
        "split_effective_date": pd.NaT,
    }])

    assert validate_event_calendar_dates(
        calendar, date(2026, 12, 14), date(2026, 12, 15),
        corporate_actions=actions,
    )


def test_event_calendar_rejects_non_session_corporate_action_date():
    actions = pd.DataFrame([{
        "code": "sh600000",
        "event_id": "dividend-001",
        "record_date": pd.Timestamp("2026-12-14"),
        "cash_pay_date": pd.Timestamp("2026-12-16"),
        "share_credit_date": pd.NaT,
        "share_ex_date": pd.NaT,
        "rights_pay_date": pd.NaT,
        "rights_credit_date": pd.NaT,
        "split_effective_date": pd.NaT,
    }])

    with pytest.raises(BacktestError, match="cash_pay_date"):
        validate_event_calendar_dates(
            [date(2026, 12, 14), date(2026, 12, 15)],
            date(2026, 12, 14),
            date(2026, 12, 16),
            corporate_actions=actions,
        )


def test_event_calendar_rejects_non_session_delisting_settlement():
    settlements = pd.DataFrame([{
        "code": "sh600000",
        "settlement_date": pd.Timestamp("2026-12-13"),
    }])

    with pytest.raises(BacktestError, match="不是交易日"):
        validate_event_calendar_dates(
            [date(2026, 12, 14)],
            date(2026, 12, 12),
            date(2026, 12, 16),
            delisting_settlements=settlements,
        )


def test_event_calendar_rejects_non_session_share_exchange():
    reorganizations = pd.DataFrame([{
        "event_id": "reorg-001",
        "source_code": "sh600000",
        "effective_date": pd.Timestamp("2026-12-13"),
    }])

    with pytest.raises(BacktestError, match="reorg-001"):
        validate_event_calendar_dates(
            [date(2026, 12, 14)],
            date(2026, 12, 12),
            date(2026, 12, 16),
            security_reorganizations=reorganizations,
        )


def test_event_calendar_ignores_dates_outside_requested_period():
    settlements = pd.DataFrame([{
        "code": "sh600000",
        "settlement_date": pd.Timestamp("2026-12-13"),
    }])

    assert validate_event_calendar_dates(
        [date(2026, 12, 14)],
        date(2026, 12, 14),
        date(2026, 12, 16),
        delisting_settlements=settlements,
    )



def test_event_calendar_rejects_non_session_cash_ex_date():
    actions = pd.DataFrame([{
        "code": "sh600000",
        "event_id": "cash-dividend-001",
        "record_date": pd.Timestamp("2026-12-14"),
        "cash_ex_date": pd.Timestamp("2026-12-16"),
        "cash_pay_date": pd.Timestamp("2026-12-18"),
    }])

    with pytest.raises(BacktestError, match="cash_ex_date"):
        validate_event_calendar_dates(
            [date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 18)],
            date(2026, 12, 14),
            date(2026, 12, 18),
            corporate_actions=actions,
        )

def test_event_calendar_rejects_delisting_settlement_after_share_exchange():
    settlements = pd.DataFrame([{
        "code": "sh600000",
        "settlement_date": pd.Timestamp("2026-12-18"),
    }])
    reorganizations = pd.DataFrame([{
        "event_id": "reorg-002",
        "source_code": "sh600000",
        "effective_date": pd.Timestamp("2026-12-15"),
    }])

    with pytest.raises(BacktestError, match="换股后仍存在原证券代码"):
        validate_event_calendar_dates(
            [date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 18)],
            date(2026, 12, 14),
            date(2026, 12, 18),
            delisting_settlements=settlements,
            security_reorganizations=reorganizations,
        )


def test_event_calendar_accepts_settlement_before_share_exchange():
    settlements = pd.DataFrame([{
        "code": "sh600000",
        "settlement_date": pd.Timestamp("2026-12-14"),
    }])
    reorganizations = pd.DataFrame([{
        "event_id": "reorg-003",
        "source_code": "sh600000",
        "effective_date": pd.Timestamp("2026-12-15"),
    }])

    assert validate_event_calendar_dates(
        [date(2026, 12, 14), date(2026, 12, 15)],
        date(2026, 12, 14),
        date(2026, 12, 15),
        delisting_settlements=settlements,
        security_reorganizations=reorganizations,
    )

