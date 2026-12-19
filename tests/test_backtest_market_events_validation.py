from datetime import date

import pandas as pd
import pytest

from ashare.backtest.market_events import (
    load_corporate_actions,
    load_delisting_settlements,
    load_security_status,
    resolve_cash_ex_date,
    status_on_day,
)
from ashare.backtest.models import BacktestError


def _base_event(**overrides):
    row = {
        "code": "sh600000",
        "record_date": "2026-12-14",
        "cash_ex_date": "",
        "cash_pay_date": "",
        "share_credit_date": "",
        "cash_per_share": 0,
        "share_ratio": 0,
        "rights_ratio": 0,
        "rights_price": 0,
        "rights_pay_date": "",
        "rights_credit_date": "",
        "split_ratio": 1,
        "split_effective_date": "",
        "share_ex_date": "",
        "event_id": "",
    }
    row.update(overrides)
    return row


def test_generated_event_ids_include_rights_and_split_dates(tmp_path):
    path = tmp_path / "corporate_actions.csv"
    pd.DataFrame([
        _base_event(
            rights_ratio=0.2, rights_price=5,
            rights_pay_date="2026-12-16",
            rights_credit_date="2026-12-18",
        ),
        _base_event(
            rights_ratio=0.2, rights_price=5,
            rights_pay_date="2026-12-17",
            rights_credit_date="2026-12-21",
        ),
        _base_event(
            split_ratio=2,
            split_effective_date="2026-12-22",
        ),
    ]).to_csv(path, index=False)

    events = load_corporate_actions(
        path, ["sh600000"], date(2026, 12, 14), date(2026, 12, 31)
    )

    assert events.event_id.is_unique
    assert len(events.event_id.unique()) == 3
    assert events.event_id.str.contains("2026-12-16").any()
    assert events.event_id.str.contains("2026-12-22").any()


def test_explicit_event_ids_are_trimmed_before_audit_output(tmp_path):
    path = tmp_path / "corporate_actions.csv"
    pd.DataFrame([
        _base_event(event_id="  issuer-event-001  "),
    ]).to_csv(path, index=False)

    events = load_corporate_actions(
        path, ["sh600000"], date(2026, 12, 14), date(2026, 12, 31)
    )

    assert events.loc[0, "event_id"] == "issuer-event-001"


def test_generated_event_id_collision_with_explicit_id_is_rejected(tmp_path):
    path = tmp_path / "corporate_actions.csv"
    generated = "sh600000|2026-12-14|||||||"
    pd.DataFrame([
        _base_event(),
        _base_event(code="sz000001", event_id=generated),
    ]).to_csv(path, index=False)

    with pytest.raises(BacktestError, match="自动生成后发生冲突"):
        load_corporate_actions(
            path, ["sh600000", "sz000001"], date(2026, 12, 14), date(2026, 12, 31)
        )



@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("cash_ex_date", "not-a-date"),
        ("cash_pay_date", "not-a-date"),
        ("share_credit_date", "2026-99-99"),
        ("rights_pay_date", "next Tuesday"),
        ("rights_credit_date", "2026/99/01"),
        ("split_effective_date", "unknown"),
        ("share_ex_date", "2026-13-40"),
    ],
)
def test_nonempty_malformed_optional_event_dates_are_rejected(
    tmp_path, field, bad_value
):
    path = tmp_path / "corporate_actions.csv"
    pd.DataFrame([_base_event(**{field: bad_value})]).to_csv(path, index=False)

    with pytest.raises(BacktestError, match=field):
        load_corporate_actions(
            path, ["sh600000"], date(2026, 12, 14), date(2026, 12, 31)
        )



def test_cash_ex_date_must_follow_record_date_and_precede_payment(tmp_path):
    path = tmp_path / "corporate_actions.csv"
    pd.DataFrame([
        _base_event(
            cash_per_share=0.5,
            cash_ex_date="2026-12-15",
            cash_pay_date="2026-12-18",
        )
    ]).to_csv(path, index=False)

    events = load_corporate_actions(
        path, ["sh600000"], date(2026, 12, 14), date(2026, 12, 31)
    )
    assert events.loc[0, "cash_ex_date"] == pd.Timestamp("2026-12-15")

    pd.DataFrame([
        _base_event(
            cash_per_share=0.5,
            cash_ex_date="2026-12-19",
            cash_pay_date="2026-12-18",
        )
    ]).to_csv(path, index=False)
    with pytest.raises(BacktestError, match="cash_pay_date 必须晚于 cash_ex_date"):
        load_corporate_actions(
            path, ["sh600000"], date(2026, 12, 14), date(2026, 12, 31)
        )


def test_cash_ex_date_infers_next_exchange_session_when_not_supplied():
    event = pd.Series({
        "record_date": pd.Timestamp("2026-12-14"),
        "cash_ex_date": pd.NaT,
    })
    calendar = [
        date(2026, 12, 14),
        date(2026, 12, 15),
        date(2026, 12, 16),
    ]

    assert resolve_cash_ex_date(event, calendar) == date(2026, 12, 15)



def test_corporate_action_settlement_on_end_date_keeps_intraday_timestamp(tmp_path):
    path = tmp_path / "corporate_actions.csv"
    pd.DataFrame([
        _base_event(
            record_date="2026-12-10",
            cash_per_share=0.5,
            cash_pay_date="2026-12-31 16:00:00",
        )
    ]).to_csv(path, index=False)

    events = load_corporate_actions(
        path, ["sh600000"], date(2026, 12, 15), date(2026, 12, 31)
    )

    assert len(events) == 1
    assert events.loc[0, "cash_pay_date"] == pd.Timestamp("2026-12-31 16:00:00")


def test_security_status_effective_on_end_date_is_included_for_whole_day(tmp_path):
    path = tmp_path / "security_status.csv"
    pd.DataFrame([{
        "code": "sh600000",
        "effective_from": "2026-12-31 16:00:00",
        "effective_to": "2026-12-31 18:00:00",
        "status": "suspended",
        "is_st": 0,
    }]).to_csv(path, index=False)

    frame = load_security_status(
        path, ["sh600000"], date(2026, 12, 31), date(2026, 12, 31)
    )

    assert len(frame) == 1
    assert status_on_day(frame, "sh600000", date(2026, 12, 31))["status"] == "suspended"


def test_delisting_settlement_on_end_date_keeps_intraday_timestamp(tmp_path):
    path = tmp_path / "delisting.csv"
    pd.DataFrame([{
        "code": "sh600000",
        "settlement_date": "2026-12-31 16:00:00",
        "cash_per_share": 1.25,
    }]).to_csv(path, index=False)

    frame = load_delisting_settlements(
        path, ["sh600000"], date(2026, 12, 31), date(2026, 12, 31)
    )

    assert len(frame) == 1
    assert frame.loc[0, "settlement_date"] == pd.Timestamp("2026-12-31 16:00:00")
