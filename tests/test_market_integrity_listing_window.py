from datetime import date, timedelta

from ashare.data.market_integrity_service import check_daily_bar_integrity
from ashare.database import DailyBar, SessionLocal, Stock, TradeCalendar


START = date(2026, 12, 14)
END = date(2026, 12, 16)


def _seed_calendar(session, open_days=None, missing_days=None):
    open_days = set(open_days if open_days is not None else (START, START + timedelta(days=1), END))
    missing_days = set(missing_days or ())
    day = START
    while day <= END:
        if day not in missing_days:
            session.add(TradeCalendar(
                market="cn",
                trade_date=day,
                is_open=1 if day in open_days else 0,
                source="test",
            ))
        day += timedelta(days=1)


def _seed_stock(session, *, listing_date, delisting_date=None, listing_status="listed"):
    session.add(Stock(
        code="sh600000",
        name="测试股票",
        market="sh",
        industry="测试",
        listing_date=listing_date,
        delisting_date=delisting_date,
        listing_status=listing_status,
        source="test",
    ))


def _seed_bar(session, trade_date):
    session.add(DailyBar(
        code="sh600000",
        trade_date=trade_date,
        open=10.0,
        high=10.5,
        low=9.8,
        close=10.2,
        volume=10000,
        amount=102000,
        source="baostock",
        adjust_type="qfq",
    ))


def _run_check():
    return check_daily_bar_integrity(
        codes=["sh600000"],
        start_date=START,
        end_date=END,
    )


def test_integrity_excludes_dates_before_stock_listing():
    session = SessionLocal()
    try:
        with session.begin():
            _seed_calendar(session)
            _seed_stock(session, listing_date=START + timedelta(days=1))
            _seed_bar(session, START + timedelta(days=1))
            _seed_bar(session, END)
        result = _run_check()
        item = result["results"][0]
        assert result["calendar_available"] is True
        assert item["status"] == "passed"
        assert item["expected_trade_days"] == 2
        assert item["missing_count"] == 0
    finally:
        session.close()


def test_integrity_excludes_dates_after_known_delisting():
    session = SessionLocal()
    try:
        with session.begin():
            _seed_calendar(session)
            _seed_stock(
                session,
                listing_date=START,
                delisting_date=START + timedelta(days=1),
                listing_status="delisted",
            )
            _seed_bar(session, START)
            _seed_bar(session, START + timedelta(days=1))
        item = _run_check()["results"][0]
        assert item["status"] == "passed"
        assert item["expected_trade_days"] == 2
        assert item["missing_count"] == 0
    finally:
        session.close()


def test_integrity_marks_missing_listing_history_unverifiable():
    session = SessionLocal()
    try:
        with session.begin():
            _seed_calendar(session)
            _seed_stock(session, listing_date=None)
            _seed_bar(session, START)
            _seed_bar(session, START + timedelta(days=1))
            _seed_bar(session, END)
        result = _run_check()
        item = result["results"][0]
        assert item["status"] == "unverifiable"
        assert result["unverifiable_count"] == 1
        assert "股票上市/退市日期信息不足" in item["unverifiable_reasons"]
    finally:
        session.close()


def test_integrity_marks_incomplete_calendar_coverage_unverifiable():
    session = SessionLocal()
    try:
        with session.begin():
            _seed_calendar(session, missing_days={END})
            _seed_stock(session, listing_date=START)
            _seed_bar(session, START)
            _seed_bar(session, START + timedelta(days=1))
        result = _run_check()
        item = result["results"][0]
        assert result["calendar_available"] is False
        assert result["calendar_missing_dates"] == [END]
        assert item["status"] == "unverifiable"
    finally:
        session.close()


def test_integrity_accepts_fully_covered_range_with_no_open_days():
    session = SessionLocal()
    try:
        with session.begin():
            _seed_calendar(session, open_days=set())
            _seed_stock(session, listing_date=START)
        result = _run_check()
        item = result["results"][0]
        assert result["calendar_available"] is True
        assert result["expected_trade_days"] == 0
        assert item["status"] == "passed"
        assert item["expected_trade_days"] == 0
    finally:
        session.close()


def test_integrity_compact_mode_keeps_summary_without_per_security_details():
    session = SessionLocal()
    try:
        with session.begin():
            _seed_calendar(session)
            _seed_stock(session, listing_date=START + timedelta(days=1))
            _seed_bar(session, START + timedelta(days=1))
            _seed_bar(session, END)
        result = check_daily_bar_integrity(
            codes=["sh600000"],
            start_date=START,
            end_date=END,
            include_details=False,
        )
        assert result["total_count"] == 1
        assert result["passed_count"] == 1
        assert result["warning_count"] == 0
        assert result["unverifiable_count"] == 0
        assert result["results"] == []
    finally:
        session.close()
