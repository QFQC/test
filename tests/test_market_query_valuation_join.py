from datetime import date

import pandas as pd

from ashare.data.market_query_service import get_daily_bars
from ashare.database import DataQuality, DailyBar, SessionLocal


def _bar(adjust_type, close, pe_ttm=None, is_st=None):
    return DailyBar(
        code="sh600000",
        trade_date=date(2026, 12, 16),
        open=close - 0.1,
        high=close + 0.2,
        low=close - 0.2,
        close=close,
        volume=1000,
        amount=close * 1000,
        pe_ttm=pe_ttm,
        pb_mrq=None,
        ps_ttm=None,
        pcf_ncf_ttm=None,
        is_st=is_st,
        source="baostock",
        adjust_type=adjust_type,
    )


def test_adjusted_daily_bars_join_point_in_time_valuation_snapshot():
    session = SessionLocal()
    try:
        session.add(_bar("qfq", 12.5))
        session.add(_bar("none", 10.5, pe_ttm=8.2, is_st=1))
        session.commit()
    finally:
        session.close()

    frame = get_daily_bars(
        "sh600000",
        start_date="2026-12-16",
        end_date="2026-12-16",
        source="baostock",
        adjust_type="qfq",
        as_dataframe=True,
    )

    assert len(frame) == 1
    assert frame.loc[0, "close"] == 12.5
    assert frame.loc[0, "pe_ttm"] == 8.2
    assert frame.loc[0, "is_st"] == 1


def test_adjusted_row_valuation_values_take_precedence_when_present():
    session = SessionLocal()
    try:
        session.add(_bar("qfq", 12.5, pe_ttm=7.1, is_st=0))
        session.add(_bar("none", 10.5, pe_ttm=8.2, is_st=1))
        session.commit()
    finally:
        session.close()

    frame = get_daily_bars(
        "sh600000",
        start_date="2026-12-16",
        end_date="2026-12-16",
        source="baostock",
        adjust_type="qfq",
        as_dataframe=True,
    )

    assert frame.loc[0, "pe_ttm"] == 7.1
    assert frame.loc[0, "is_st"] == 0



def test_failed_quality_audit_rows_are_excluded_only_when_requested():
    session = SessionLocal()
    try:
        session.add(_bar("qfq", 12.5))
        session.add(DataQuality(
            code="sh600000",
            trade_date=date(2026, 12, 16),
            source="baostock",
            adjust_type="qfq",
            quality_status="failed",
            checks_json="{}",
            issues_json='["OHLC关系异常"]',
        ))
        session.commit()
    finally:
        session.close()

    # Raw market-data inspection keeps its historical behavior by default.
    raw = get_daily_bars(
        "sh600000",
        start_date="2026-12-16",
        end_date="2026-12-16",
        source="baostock",
        adjust_type="qfq",
        as_dataframe=True,
    )
    research = get_daily_bars(
        "sh600000",
        start_date="2026-12-16",
        end_date="2026-12-16",
        source="baostock",
        adjust_type="qfq",
        as_dataframe=True,
        exclude_failed_quality=True,
    )

    assert len(raw) == 1
    assert research.empty


def test_failed_quality_filter_matches_full_data_identity():
    session = SessionLocal()
    try:
        session.add(_bar("qfq", 12.5))
        session.add(_bar("hfq", 11.5))
        session.add(DataQuality(
            code="sh600000",
            trade_date=date(2026, 12, 16),
            source="baostock",
            adjust_type="qfq",
            quality_status="failed",
            checks_json="{}",
            issues_json='["问题"]',
        ))
        session.add(DataQuality(
            code="sh600000",
            trade_date=date(2026, 12, 16),
            source="baostock",
            adjust_type="hfq",
            quality_status="passed",
            checks_json="{}",
            issues_json="[]",
        ))
        session.commit()
    finally:
        session.close()

    research = get_daily_bars(
        "sh600000",
        start_date="2026-12-16",
        end_date="2026-12-16",
        source="baostock",
        adjust_type="hfq",
        as_dataframe=True,
        exclude_failed_quality=True,
    )

    assert len(research) == 1
    assert research.loc[0, "adjust_type"] == "hfq"



def test_research_query_does_not_join_failed_valuation_snapshot():
    session = SessionLocal()
    try:
        session.add(_bar("qfq", 12.5))
        session.add(_bar("none", 10.5, pe_ttm=8.2, is_st=1))
        session.add(DataQuality(
            code="sh600000",
            trade_date=date(2026, 12, 16),
            source="baostock",
            adjust_type="qfq",
            quality_status="passed",
            checks_json="{}",
            issues_json="[]",
        ))
        session.add(DataQuality(
            code="sh600000",
            trade_date=date(2026, 12, 16),
            source="baostock",
            adjust_type="none",
            quality_status="failed",
            checks_json="{}",
            issues_json='["估值快照质量异常"]',
        ))
        session.commit()
    finally:
        session.close()

    frame = get_daily_bars(
        "sh600000",
        start_date="2026-12-16",
        end_date="2026-12-16",
        source="baostock",
        adjust_type="qfq",
        as_dataframe=True,
        exclude_failed_quality=True,
    )

    assert len(frame) == 1
    assert pd.isna(frame.loc[0, "pe_ttm"])
    assert pd.isna(frame.loc[0, "is_st"])


def test_research_query_requires_explicit_passed_quality_and_excludes_pending_and_unverified():
    session = SessionLocal()
    try:
        session.add_all([
            _bar("qfq", 12.5),
            _bar("hfq", 11.5),
            _bar("none", 10.5, pe_ttm=8.2, is_st=1),
        ])
        session.add_all([
            DataQuality(
                code="sh600000", trade_date=date(2026, 12, 16),
                source="baostock", adjust_type="qfq",
                quality_status="pending", checks_json="{}", issues_json="[]",
            ),
            DataQuality(
                code="sh600000", trade_date=date(2026, 12, 16),
                source="baostock", adjust_type="qfq",
                quality_status="passed", checks_json="{}", issues_json="[]",
            ),
            DataQuality(
                code="sh600000", trade_date=date(2026, 12, 16),
                source="baostock", adjust_type="none",
                quality_status="pending", checks_json="{}", issues_json="[]",
            ),
        ])
        session.commit()
    finally:
        session.close()

    raw = get_daily_bars(
        "sh600000", start_date="2026-12-16", end_date="2026-12-16",
        source="baostock", adjust_type="qfq", as_dataframe=True,
    )
    research = get_daily_bars(
        "sh600000", start_date="2026-12-16", end_date="2026-12-16",
        source="baostock", adjust_type="qfq", as_dataframe=True,
        exclude_failed_quality=True,
    )
    assert len(raw) == 1
    assert research.empty


def test_research_query_requires_passed_quality_for_adjustment_and_valuation_snapshot():
    session = SessionLocal()
    try:
        session.add_all([
            _bar("qfq", 12.5),
            _bar("none", 10.5, pe_ttm=8.2, is_st=1),
        ])
        session.add(DataQuality(
            code="sh600000", trade_date=date(2026, 12, 16),
            source="baostock", adjust_type="qfq",
            quality_status="passed", checks_json="{}", issues_json="[]",
        ))
        session.add(DataQuality(
            code="sh600000", trade_date=date(2026, 12, 16),
            source="baostock", adjust_type="none",
            quality_status="pending", checks_json="{}", issues_json="[]",
        ))
        session.commit()
    finally:
        session.close()

    frame = get_daily_bars(
        "sh600000", start_date="2026-12-16", end_date="2026-12-16",
        source="baostock", adjust_type="qfq", as_dataframe=True,
        exclude_failed_quality=True,
    )
    assert len(frame) == 1
    assert pd.isna(frame.loc[0, "pe_ttm"])
    assert pd.isna(frame.loc[0, "is_st"])
