from datetime import date, datetime

import pytest

from ashare.database import DataQuality, SessionLocal
from ashare.data.data_quality_service import summarize_data_quality


def _record(
    code,
    trade_date,
    status,
    issues,
    *,
    source="baostock",
    adjust_type="qfq",
    checked_at=None,
):
    return DataQuality(
        code=code,
        trade_date=trade_date,
        source=source,
        adjust_type=adjust_type,
        quality_status=status,
        checks_json="{}",
        issues_json=issues,
        checked_at=checked_at or datetime(2026, 12, 18, 9, 0),
    )


def test_quality_summary_aggregates_full_range_and_ranks_sample_deterministically():
    session = SessionLocal()
    try:
        session.add_all([
            _record("sh600000", date(2026, 12, 1), "passed", "[]"),
            _record(
                "sh600001", date(2026, 12, 2), "failed",
                '["OHLC关系异常", "成交量缺失"]',
                checked_at=datetime(2026, 12, 18, 8, 0),
            ),
            _record(
                "sh600002", date(2026, 12, 3), "failed",
                '["OHLC关系异常", "成交额缺失"]',
                checked_at=datetime(2026, 12, 18, 9, 0),
            ),
            _record(
                "sh600003", date(2026, 12, 3), "warning",
                '["其他问题"]',
                checked_at=datetime(2026, 12, 18, 10, 0),
            ),
        ])
        session.commit()

        result = summarize_data_quality(
            session,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 3),
            issue_limit=3,
        )
    finally:
        session.close()

    assert result["total_records"] == 4
    assert result["status_counts"] == {
        "failed": 2, "passed": 1, "warning": 1
    }
    assert result["passed_records"] == 1
    assert result["failed_records"] == 2
    assert result["other_status_records"] == 1
    assert result["pass_rate"] == 0.25
    assert result["failure_rate"] == 0.5
    assert result["issue_scan"] == {
        "limit": 2,
        "scanned_records": 2,
        "truncated": True,
        "records_with_issues": 2,
        "malformed_issue_records": 0,
    }
    assert result["top_issues"] == [
        {"issue": "OHLC关系异常", "records": 2},
        {"issue": "成交额缺失", "records": 1},
        {"issue": "其他问题", "records": 1},
    ]


def test_quality_summary_applies_source_and_adjustment_filters():
    session = SessionLocal()
    try:
        session.add_all([
            _record("sh600000", date(2026, 12, 1), "failed", '["bad"]'),
            _record(
                "sz000001", date(2026, 12, 1), "passed", "[]",
                source="other", adjust_type="none",
            ),
        ])
        session.commit()

        result = summarize_data_quality(
            session,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 1),
            source="baostock",
            adjust_type="none",
        )
    finally:
        session.close()

    assert result["total_records"] == 0
    assert result["pass_rate"] is None
    assert result["failure_rate"] is None
    assert result["top_issues"] == []


def test_quality_summary_counts_malformed_issue_payloads_without_failing():
    session = SessionLocal()
    try:
        session.add(_record(
            "sh600000", date(2026, 12, 1), "failed", "{invalid-json"
        ))
        session.commit()

        result = summarize_data_quality(
            session,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 1),
        )
    finally:
        session.close()

    assert result["total_records"] == 1
    assert result["issue_scan"]["malformed_issue_records"] == 1
    assert result["top_issues"] == []


@pytest.mark.parametrize("issue_limit", [0, -1, 10001, True, 1.5])
def test_quality_summary_rejects_invalid_issue_scan_limit(issue_limit):
    session = SessionLocal()
    try:
        with pytest.raises(ValueError, match="issue_limit"):
            summarize_data_quality(
                session,
                start_date=date(2026, 12, 1),
                end_date=date(2026, 12, 1),
                issue_limit=issue_limit,
            )
    finally:
        session.close()


def test_quality_summary_rejects_reversed_date_range():
    session = SessionLocal()
    try:
        with pytest.raises(ValueError, match="start_date"):
            summarize_data_quality(
                session,
                start_date=date(2026, 12, 2),
                end_date=date(2026, 12, 1),
            )
    finally:
        session.close()
