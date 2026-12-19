"""Fail-fast validation for event dates consumed by the daily backtest loop."""

from __future__ import annotations

import pandas as pd

from .models import BacktestError


def validate_event_calendar_dates(
    calendar,
    start_date,
    end_date,
    *,
    corporate_actions=None,
    delisting_settlements=None,
    security_reorganizations=None,
):
    """Reject event dates that the engine's session-driven loop would silently skip.

    The simulator applies event transitions only while iterating exchange sessions.
    CSV dates that fall inside the requested period must therefore map to an
    actual session. Dates outside the period are left untouched.
    """
    sessions = set(calendar)
    checks = (
        (
            corporate_actions,
            (
                "record_date",
                "cash_ex_date",
                "cash_pay_date",
                "share_credit_date",
                "share_ex_date",
                "rights_pay_date",
                "rights_credit_date",
                "split_effective_date",
            ),
            "公司行为",
            "code",
        ),
        (
            delisting_settlements,
            ("settlement_date",),
            "退市现金结算",
            "code",
        ),
        (
            security_reorganizations,
            ("effective_date",),
            "证券换股变更",
            "source_code",
        ),
    )
    for frame, columns, label, code_column in checks:
        if frame is None or frame.empty:
            continue
        for row in frame.itertuples(index=False):
            code = str(getattr(row, code_column, ""))
            event_id = str(getattr(row, "event_id", "") or "")
            for column in columns:
                value = getattr(row, column, None)
                if value is None or pd.isna(value):
                    continue
                event_day = pd.Timestamp(value).date()
                if not start_date <= event_day <= end_date:
                    continue
                if event_day not in sessions:
                    identity = f" event_id={event_id}" if event_id else ""
                    raise BacktestError(
                        f"{label}日期不是交易日，事件会被回测日循环跳过："
                        f"{code}{identity} {column}={event_day}。"
                        "请核对来源，并将事件执行日期修正为对应的实际交易日。"
                    )

    # A share-only exchange removes the source-code position before the
    # settlement phase runs. A later cash settlement keyed to that old code
    # would otherwise be silently recorded as a zero-quantity settlement,
    # while the converted target position remains open.
    if (
        delisting_settlements is not None
        and not delisting_settlements.empty
        and security_reorganizations is not None
        and not security_reorganizations.empty
    ):
        for reorganization in security_reorganizations.itertuples(index=False):
            source_code = str(reorganization.source_code)
            effective_day = pd.Timestamp(reorganization.effective_date).date()
            conflicting = delisting_settlements[
                (delisting_settlements.code.astype(str) == source_code)
                & (
                    delisting_settlements.settlement_date.dt.date
                    >= effective_day
                )
            ]
            if not conflicting.empty:
                settlement_day = conflicting.iloc[0].settlement_date.date()
                event_id = str(getattr(reorganization, "event_id", "") or "")
                raise BacktestError(
                    "证券换股后仍存在原证券代码的退市现金结算，"
                    "结算权益无法自动映射到换股后证券："
                    f"{source_code} event_id={event_id} "
                    f"effective_date={effective_day} settlement_date={settlement_day}。"
                    "请核实法律结算条款并提供无冲突的事件序列。"
                )

    return True
