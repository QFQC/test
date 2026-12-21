from datetime import date, timedelta
import pytest
from ashare.database import DailyBar, DataQuality, SessionLocal, Stock, TradeCalendar
from ashare.data.market_coverage_service import summarize_market_coverage


def test_market_coverage_uses_exchange_calendar_listing_dates_and_quality():
    s=SessionLocal(); codes=("v110001","v110002"); days=(date(2026,12,14),date(2026,12,15))
    try:
        s.add_all([Stock(code=codes[0],name="A",market="SH",listing_date=days[0]),
                   Stock(code=codes[1],name="B",market="SZ",listing_date=days[0]),
                   TradeCalendar(market="V110",trade_date=days[0],is_open=1),
                   TradeCalendar(market="V110",trade_date=days[1],is_open=1),
                   DailyBar(code=codes[0],trade_date=days[0],open=10,high=10,low=10,close=10,volume=1,amount=10,source="v110",adjust_type="qfq"),
                   DataQuality(code=codes[0],trade_date=days[0],source="v110",adjust_type="qfq",quality_status="failed",issues_json='["bad"]'),
                   DataQuality(code=codes[1],trade_date=days[1],source="v110",adjust_type="qfq",quality_status="failed",issues_json='["missing bar"]')])
        s.commit()
        r=summarize_market_coverage(s,start_date=days[0],end_date=days[1],source="v110")
    finally:
        s.rollback()
        s.query(DataQuality).filter(DataQuality.code.in_(codes)).delete(synchronize_session=False)
        s.query(DailyBar).filter(DailyBar.code.in_(codes)).delete(synchronize_session=False)
        s.query(Stock).filter(Stock.code.in_(codes)).delete(synchronize_session=False)
        s.query(TradeCalendar).filter(TradeCalendar.market=="V110",TradeCalendar.trade_date.in_(days)).delete(synchronize_session=False)
        s.commit(); s.close()
    assert r["calendar"]["open_trade_days"] == 2
    assert r["daily"][0]["expected_symbols"] == 2
    assert r["daily"][0]["failed_quality_symbols"] == 1
    assert r["daily"][0]["researchable_symbols"] == 0
    assert r["daily"][1]["missing_symbols"] == 2
    # Failed quality rows are counted even when the corresponding bar is absent.
    assert r["daily"][1]["failed_quality_symbols"] == 1
    assert r["totals"]["failed_quality_observations"] == 2


@pytest.mark.parametrize("limit",[0,-1,501,True,1.5])
def test_market_coverage_rejects_invalid_limit(limit):
    s=SessionLocal()
    try:
        with pytest.raises(ValueError,match="sample_limit"):
            summarize_market_coverage(s,start_date=date(2026,1,1),end_date=date(2026,1,2),sample_limit=limit)
    finally: s.close()


def test_market_coverage_rejects_reversed_dates():
    s=SessionLocal()
    try:
        with pytest.raises(ValueError,match="start_date"):
            summarize_market_coverage(s,start_date=date(2026,1,2),end_date=date(2026,1,1))
    finally: s.close()

def test_market_coverage_empty_calendar_returns_undefined_rates():
    session = SessionLocal()
    try:
        result = summarize_market_coverage(
            session,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 2),
            source="empty-calendar-test",
        )
    finally:
        session.close()
    assert result["calendar"]["open_trade_days"] == 0
    assert result["daily"] == []
    assert result["totals"]["bar_coverage_rate"] is None
    assert result["totals"]["researchable_coverage_rate"] is None

def test_market_coverage_reports_bars_without_quality_audit_as_unverified():
    session = SessionLocal()
    code = "v110003"
    day = date(2026, 12, 16)
    try:
        session.add_all([
            Stock(code=code, name="C", market="SH", listing_date=day),
            TradeCalendar(market="V110", trade_date=day, is_open=1),
            DailyBar(
                code=code, trade_date=day, open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110",
                adjust_type="qfq",
            ),
        ])
        session.commit()
        result = summarize_market_coverage(
            session, start_date=day, end_date=day, source="v110"
        )
        assert result["totals"]["bar_observations"] == 1
        assert result["totals"]["unverified_quality_observations"] == 1
        assert result["daily"][0]["unverified_quality_symbols"] == 1
        assert result["samples"]["unverified_quality"] == [
            {"trade_date": day.isoformat(), "code": code}
        ]
        assert result["samples"]["unverified_quality_truncated"] is False
    finally:
        session.rollback()
        session.query(DataQuality).filter(DataQuality.code == code).delete(synchronize_session=False)
        session.query(DailyBar).filter(DailyBar.code == code).delete(synchronize_session=False)
        session.query(Stock).filter(Stock.code == code).delete(synchronize_session=False)
        session.query(TradeCalendar).filter(TradeCalendar.market == "V110", TradeCalendar.trade_date == day).delete(synchronize_session=False)
        session.commit()
        session.close()


def test_market_coverage_bounds_unverified_quality_samples():
    session = SessionLocal()
    codes = ("v110004", "v110005")
    day = date(2026, 12, 17)
    try:
        session.add_all([
            Stock(code=code, name=code, market="SH", listing_date=day)
            for code in codes
        ])
        session.add(TradeCalendar(market="V110", trade_date=day, is_open=1))
        session.add_all([
            DailyBar(
                code=code, trade_date=day, open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110",
                adjust_type="qfq",
            )
            for code in codes
        ])
        session.commit()

        result = summarize_market_coverage(
            session, start_date=day, end_date=day,
            source="v110", sample_limit=1,
        )

        assert result["totals"]["unverified_quality_observations"] == 2
        assert result["daily"][0]["unverified_quality_symbols"] == 2
        assert result["samples"]["unverified_quality"] == [
            {"trade_date": day.isoformat(), "code": codes[0]}
        ]
        assert result["samples"]["unverified_quality_truncated"] is True
    finally:
        session.rollback()
        session.query(DataQuality).filter(DataQuality.code.in_(codes)).delete(
            synchronize_session=False
        )
        session.query(DailyBar).filter(DailyBar.code.in_(codes)).delete(
            synchronize_session=False
        )
        session.query(Stock).filter(Stock.code.in_(codes)).delete(
            synchronize_session=False
        )
        session.query(TradeCalendar).filter(
            TradeCalendar.market == "V110",
            TradeCalendar.trade_date == day,
        ).delete(synchronize_session=False)
        session.commit()
        session.close()

def test_market_coverage_uses_inclusive_delisting_and_excludes_unknown_listing():
    session = SessionLocal()
    day = date(2026, 12, 18)
    listed_code = "v110006"
    delisted_code = "v110007"
    unknown_code = "v110008"
    try:
        session.add_all([
            Stock(
                code=listed_code, name="Listed", market="SH",
                listing_date=day,
            ),
            Stock(
                code=delisted_code, name="Delisted on session", market="SZ",
                listing_date=date(2020, 1, 1), delisting_date=day,
            ),
            Stock(
                code=unknown_code, name="Unknown listing", market="SH",
                listing_date=None,
            ),
            TradeCalendar(market="V110", trade_date=day, is_open=1),
            DailyBar(
                code=listed_code, trade_date=day, open=10, high=10,
                low=10, close=10, volume=1, amount=10,
                source="v110", adjust_type="qfq",
            ),
            DailyBar(
                code=delisted_code, trade_date=day, open=10, high=10,
                low=10, close=10, volume=1, amount=10,
                source="v110", adjust_type="qfq",
            ),
            DailyBar(
                code=unknown_code, trade_date=day, open=10, high=10,
                low=10, close=10, volume=1, amount=10,
                source="v110", adjust_type="qfq",
            ),
        ])
        session.commit()

        result = summarize_market_coverage(
            session, start_date=day, end_date=day, source="v110"
        )
    finally:
        session.rollback()
        session.query(DataQuality).filter(
            DataQuality.code.in_((listed_code, delisted_code, unknown_code))
        ).delete(synchronize_session=False)
        session.query(DailyBar).filter(
            DailyBar.code.in_((listed_code, delisted_code, unknown_code))
        ).delete(synchronize_session=False)
        session.query(Stock).filter(
            Stock.code.in_((listed_code, delisted_code, unknown_code))
        ).delete(synchronize_session=False)
        session.query(TradeCalendar).filter(
            TradeCalendar.market == "V110",
            TradeCalendar.trade_date == day,
        ).delete(synchronize_session=False)
        session.commit()
        session.close()

    assert result["universe"]["unknown_listing_date_symbols"] >= 1
    assert result["daily"][0]["expected_symbols"] == 2
    assert result["daily"][0]["bar_symbols"] == 2
    assert result["totals"]["bar_observations"] == 2

def test_market_coverage_aggregates_multiple_quality_rows_per_symbol_day():
    session = SessionLocal()
    day = date(2026, 12, 18)
    failed_code = "v110009"
    passed_code = "v110010"
    codes = (failed_code, passed_code)
    try:
        session.add_all([
            Stock(code=code, name=code, market="SH", listing_date=day)
            for code in codes
        ])
        session.add(TradeCalendar(market="V110", trade_date=day, is_open=1))
        session.add_all([
            DailyBar(
                code=code, trade_date=day, open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110",
                adjust_type="qfq",
            )
            for code in codes
        ])
        # Duplicate audit observations are valid history. A passing row
        # must not hide a failed row for the same symbol-day.
        session.add_all([
            DataQuality(
                code=failed_code, trade_date=day, source="v110",
                adjust_type="qfq", quality_status="passed", issues_json="[]",
            ),
            DataQuality(
                code=failed_code, trade_date=day, source="v110",
                adjust_type="qfq", quality_status="failed",
                issues_json='["bad"]',
            ),
            DataQuality(
                code=passed_code, trade_date=day, source="v110",
                adjust_type="qfq", quality_status="passed", issues_json="[]",
            ),
        ])
        session.commit()
        result = summarize_market_coverage(
            session, start_date=day, end_date=day, source="v110"
        )
    finally:
        session.rollback()
        session.query(DataQuality).filter(DataQuality.code.in_(codes)).delete(
            synchronize_session=False
        )
        session.query(DailyBar).filter(DailyBar.code.in_(codes)).delete(
            synchronize_session=False
        )
        session.query(Stock).filter(Stock.code.in_(codes)).delete(
            synchronize_session=False
        )
        session.query(TradeCalendar).filter(
            TradeCalendar.market == "V110", TradeCalendar.trade_date == day
        ).delete(synchronize_session=False)
        session.commit()
        session.close()

    assert result["daily"][0]["failed_quality_symbols"] == 1
    assert result["daily"][0]["unverified_quality_symbols"] == 0
    assert result["daily"][0]["researchable_symbols"] == 1
    assert result["totals"]["failed_quality_observations"] == 1



def test_market_coverage_normalizes_source_filter_whitespace():
    session = SessionLocal()
    day = date(2026, 12, 18)
    code = "v110011"
    try:
        session.add_all([
            Stock(code=code, name="Source normalization", market="SH",
                  listing_date=day),
            TradeCalendar(market="V110", trade_date=day, is_open=1),
            DailyBar(
                code=code, trade_date=day, open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110",
                adjust_type="qfq",
            ),
        ])
        session.commit()
        result = summarize_market_coverage(
            session, start_date=day, end_date=day, source=" v110 "
        )
        assert result["filters"]["source"] == "v110"
        assert result["totals"]["bar_observations"] == 1
    finally:
        session.rollback()
        session.query(DataQuality).filter(DataQuality.code == code).delete(
            synchronize_session=False
        )
        session.query(DailyBar).filter(DailyBar.code == code).delete(
            synchronize_session=False
        )
        session.query(Stock).filter(Stock.code == code).delete(
            synchronize_session=False
        )
        session.query(TradeCalendar).filter(
            TradeCalendar.market == "V110", TradeCalendar.trade_date == day
        ).delete(synchronize_session=False)
        session.commit()
        session.close()






def test_market_coverage_filters_both_calendar_and_security_universe_by_market():
    session = SessionLocal()
    cn_day = date(2026, 12, 18)
    hk_day = date(2026, 12, 17)
    codes = ("v110012", "v110013", "v110014")
    try:
        session.add_all([
            Stock(code=codes[0], name="Shanghai", market="sh", listing_date=cn_day),
            Stock(code=codes[1], name="Shenzhen", market="sz", listing_date=cn_day),
            Stock(code=codes[2], name="Hong Kong", market="hk", listing_date=hk_day),
            TradeCalendar(market="cn", trade_date=cn_day, is_open=1),
            TradeCalendar(market="hk", trade_date=hk_day, is_open=1),
            DailyBar(
                code=codes[0], trade_date=cn_day, open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110", adjust_type="qfq",
            ),
            DailyBar(
                code=codes[2], trade_date=hk_day, open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110", adjust_type="qfq",
            ),
        ])
        session.commit()
        cn_result = summarize_market_coverage(
            session, start_date=cn_day, end_date=cn_day, source="v110", market="cn"
        )
        hk_result = summarize_market_coverage(
            session, start_date=hk_day, end_date=hk_day, source="v110", market="hk"
        )
    finally:
        session.rollback()
        session.query(DataQuality).filter(DataQuality.code.in_(codes)).delete(synchronize_session=False)
        session.query(DailyBar).filter(DailyBar.code.in_(codes)).delete(synchronize_session=False)
        session.query(Stock).filter(Stock.code.in_(codes)).delete(synchronize_session=False)
        session.query(TradeCalendar).filter(
            TradeCalendar.market.in_(("cn", "hk")),
            TradeCalendar.trade_date.in_((cn_day, hk_day)),
        ).delete(synchronize_session=False)
        session.commit()
        session.close()

    assert cn_result["universe"]["known_listing_date_symbols"] == 2
    assert cn_result["daily"][0]["expected_symbols"] == 2
    assert cn_result["daily"][0]["bar_symbols"] == 1
    assert hk_result["universe"]["known_listing_date_symbols"] == 1
    assert hk_result["daily"][0]["expected_symbols"] == 1
    assert hk_result["daily"][0]["bar_symbols"] == 1



@pytest.mark.parametrize("market", ["CNX", "us", "cn-mainland", "unknown"])
def test_market_coverage_rejects_unsupported_market(market):
    session = SessionLocal()
    try:
        with pytest.raises(ValueError, match="market must be cn or hk"):
            summarize_market_coverage(
                session,
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 2),
                market=market,
            )
    finally:
        session.close()



def test_market_coverage_batches_sessions_without_cross_day_universe_leaks():
    session = SessionLocal()
    first_day = date(2026, 1, 5)
    days = [first_day + timedelta(days=index) for index in range(21)]
    code = "v110015"
    try:
        session.add_all([
            Stock(
                code=code, name="Late listing", market="SH",
                listing_date=days[-1],
            ),
            *[
                TradeCalendar(market="V110", trade_date=day, is_open=1)
                for day in days
            ],
            DailyBar(
                code=code, trade_date=days[0], open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110",
                adjust_type="qfq",
            ),
            DailyBar(
                code=code, trade_date=days[-1], open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110",
                adjust_type="qfq",
            ),
            DataQuality(
                code=code, trade_date=days[0], source="v110",
                adjust_type="qfq", quality_status="failed",
                issues_json='["before listing"]',
            ),
            DataQuality(
                code=code, trade_date=days[-1], source="v110",
                adjust_type="qfq", quality_status="failed",
                issues_json='["failed at listing"]',
            ),
        ])
        session.commit()
        result = summarize_market_coverage(
            session, start_date=days[0], end_date=days[-1], source="v110"
        )
    finally:
        session.rollback()
        session.query(DataQuality).filter(DataQuality.code == code).delete(
            synchronize_session=False
        )
        session.query(DailyBar).filter(DailyBar.code == code).delete(
            synchronize_session=False
        )
        session.query(Stock).filter(Stock.code == code).delete(
            synchronize_session=False
        )
        session.query(TradeCalendar).filter(
            TradeCalendar.market == "V110",
            TradeCalendar.trade_date.in_(days),
        ).delete(synchronize_session=False)
        session.commit()
        session.close()

    assert len(result["daily"]) == 21
    assert result["daily"][0]["expected_symbols"] == 0
    assert result["daily"][0]["bar_symbols"] == 0
    assert result["daily"][-1]["expected_symbols"] == 1
    assert result["daily"][-1]["bar_symbols"] == 1
    assert result["daily"][-1]["failed_quality_symbols"] == 1
    assert result["totals"]["expected_observations"] == 1
    assert result["totals"]["failed_quality_observations"] == 1


def test_market_coverage_counts_other_quality_states_and_excludes_them_from_researchable():
    session = SessionLocal()
    day = date(2026, 12, 19)
    codes = ("v110016", "v110017", "v110018")
    try:
        session.add_all([
            Stock(code=code, name=code, market="SH", listing_date=day)
            for code in codes
        ])
        session.add(TradeCalendar(market="V110", trade_date=day, is_open=1))
        session.add_all([
            DailyBar(
                code=code, trade_date=day, open=10, high=10, low=10,
                close=10, volume=1, amount=10, source="v110",
                adjust_type="qfq",
            )
            for code in codes
        ])
        session.add_all([
            DataQuality(
                code=codes[0], trade_date=day, source="v110",
                adjust_type="qfq", quality_status="passed", issues_json="[]",
            ),
            DataQuality(
                code=codes[1], trade_date=day, source="v110",
                adjust_type="qfq", quality_status="pending", issues_json="[]",
            ),
        ])
        session.commit()
        result = summarize_market_coverage(
            session, start_date=day, end_date=day, source="v110"
        )
    finally:
        session.rollback()
        session.query(DataQuality).filter(DataQuality.code.in_(codes)).delete(synchronize_session=False)
        session.query(DailyBar).filter(DailyBar.code.in_(codes)).delete(synchronize_session=False)
        session.query(Stock).filter(Stock.code.in_(codes)).delete(synchronize_session=False)
        session.query(TradeCalendar).filter(
            TradeCalendar.market == "V110", TradeCalendar.trade_date == day
        ).delete(synchronize_session=False)
        session.commit()
        session.close()

    daily = result["daily"][0]
    assert daily["passed_quality_symbols"] == 1
    assert daily["other_quality_symbols"] == 1
    assert daily["unverified_quality_symbols"] == 1
    assert daily["researchable_symbols"] == 1
    assert result["totals"]["passed_quality_observations"] == 1
    assert result["totals"]["other_quality_observations"] == 1
    assert result["samples"]["other_quality"] == [
        {"trade_date": day.isoformat(), "code": codes[1]}
    ]


def test_market_coverage_api_rejects_unsupported_market():
    from fastapi import HTTPException
    from ashare import web

    with pytest.raises(HTTPException) as error:
        web.market_data_coverage(
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 2),
            market="us",
            source="baostock",
            adjust_type="qfq",
            sample_limit=100,
        )

    assert error.value.status_code == 422
    assert error.value.detail == "market must be cn or hk"
