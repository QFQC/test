from decimal import Decimal

import ashare.auth.service as auth_service
import ashare.paper_trading.service as paper_service
from ashare.web import PaperAccountCreateRequest, create_paper_account_api


def test_create_paper_account_claims_returned_account_id(monkeypatch):
    created = []
    monkeypatch.setattr(
        paper_service,
        "create_account",
        lambda name, initial_cash, **kwargs: (
            created.append({"name": name, "initial_cash": initial_cash, **kwargs})
            or {"account_id": "paper-123", "name": name}
        ),
    )

    result = create_paper_account_api(
        PaperAccountCreateRequest(name="My strategy", initial_cash=Decimal("10000")),
        user={"id": "user-123"},
    )

    assert result["account_id"] == "paper-123"
    assert created == [{"name": "My strategy", "initial_cash": Decimal("10000"), "owner_id": "user-123"}]



def test_paper_valuation_fails_closed_when_latest_price_quality_failed(
    reset_global_test_database,
):
    from datetime import date, datetime
    from decimal import Decimal
    from ashare.database import DataQuality, DailyBar, PaperPosition, SessionLocal
    from ashare.paper_trading.service import create_account
    from ashare.web import paper_account_valuation_api

    account_id = create_account("valuation-quality", "10000")["account_id"]
    earlier = date(2026, 12, 18)
    latest = date(2026, 12, 21)
    with SessionLocal() as session, session.begin():
        session.add(PaperPosition(
            account_id=account_id, code="sh600000", quantity=100,
            sellable_quantity=100, average_cost=Decimal("10"),
            version=1, updated_at=datetime(2026, 12, 21),
        ))
        session.add(DataQuality(
            code="sh600000", trade_date=latest, source="baostock",
            adjust_type="none", quality_status="passed",
        ))
        for day, close, status in (
            (earlier, 10.0, "passed"),
            (latest, 12.0, "failed"),
        ):
            session.add(DailyBar(
                code="sh600000", trade_date=day,
                open=close, high=close, low=close, close=close,
                volume=100000, amount=1000000, source="baostock",
                adjust_type="none", quality_status=status,
            ))
            session.add(DataQuality(
                code="sh600000", trade_date=day, source="baostock",
                adjust_type="none", quality_status=status,
            ))

    result = paper_account_valuation_api(account_id, user=None)
    assert result["valuation_complete"] is False
    assert result["market_value"] is None
    assert result["total_equity"] is None
    assert result["positions"][0]["last_price"] is None


def test_paper_valuation_uses_latest_quality_approved_price(
    reset_global_test_database,
):
    from datetime import date, datetime
    from decimal import Decimal
    from ashare.database import DataQuality, DailyBar, PaperPosition, SessionLocal
    from ashare.paper_trading.service import create_account
    from ashare.web import paper_account_valuation_api

    account_id = create_account("valuation-quality-pass", "10000")["account_id"]
    day = date(2026, 12, 21)
    with SessionLocal() as session, session.begin():
        session.add(PaperPosition(
            account_id=account_id, code="sh600000", quantity=100,
            sellable_quantity=100, average_cost=Decimal("10"),
            version=1, updated_at=datetime(2026, 12, 21),
        ))
        session.add(DailyBar(
            code="sh600000", trade_date=day,
            open=11.0, high=11.0, low=11.0, close=11.0,
            volume=100000, amount=1100000, source="baostock",
            adjust_type="none", quality_status="passed",
        ))
        # Adjusted close must not be mixed with raw execution cost/quantity.
        session.add(DailyBar(
            code="sh600000", trade_date=day,
            open=99.0, high=99.0, low=99.0, close=99.0,
            volume=100000, amount=9900000, source="baostock",
            adjust_type="qfq", quality_status="passed",
        ))
        session.add(DataQuality(
            code="sh600000", trade_date=day, source="baostock",
            adjust_type="qfq", quality_status="passed",
        ))
        session.add(DataQuality(
            code="sh600000", trade_date=day, source="baostock",
            adjust_type="none", quality_status="passed",
        ))

    result = paper_account_valuation_api(account_id, user=None)
    assert result["valuation_complete"] is True
    assert result["market_value"] == "1100.0"
    assert result["total_equity"] == "11100.0000"
    assert result["price_source"] == "baostock/none"



def test_paper_nav_history_rebuilds_only_calendar_days_and_returns_evidence(
    reset_global_test_database, monkeypatch,
):
    from datetime import date, timedelta
    from ashare.database import SessionLocal, TradeCalendar, now_shanghai_naive
    from ashare.ml import model_lifecycle_nav
    from ashare.paper_trading.service import create_account
    from ashare.web import paper_account_nav_history_api

    account_id = create_account("nav-history", "10000")["account_id"]
    trade_day = now_shanghai_naive().date()
    with SessionLocal() as session, session.begin():
        session.add_all([
            TradeCalendar(market="cn", trade_date=trade_day, is_open=1, source="test"),
            TradeCalendar(market="cn", trade_date=date.today() - timedelta(days=1), is_open=1, source="test"),
        ])

    calls = []
    monkeypatch.setattr(
        model_lifecycle_nav,
        "reconstruct_daily_nav",
        lambda session, **kwargs: calls.append(kwargs) or {
            "cash": Decimal("10000"),
            "market_value": Decimal("0"),
            "nav": Decimal("10000"),
            "input_sha256": "a" * 64,
        },
    )

    result = paper_account_nav_history_api(
        account_id,
        start_date=trade_day - timedelta(days=2),
        end_date=trade_day,
        limit=252,
        user=None,
    )

    assert len(result["items"]) == 1
    assert result["items"][0]["trade_date"] == trade_day.isoformat()
    assert result["items"][0]["cash"] == "10000"
    assert result["items"][0]["market_value"] == "0"
    assert result["items"][0]["nav"] == "10000"
    assert result["reconstruction"] == "paper_ledger_and_fills_with_quality_approved_daily_bars"
    assert calls[0]["account_id"] == account_id
    assert calls[0]["trade_date"] == trade_day
    assert calls[0]["source"] == "baostock"


def test_paper_nav_history_fails_closed_without_partial_curve(
    reset_global_test_database, monkeypatch,
):
    from datetime import date
    import pytest
    from fastapi import HTTPException
    from ashare.database import SessionLocal, TradeCalendar, now_shanghai_naive
    from ashare.ml import model_lifecycle_nav
    from ashare.ml.model_lifecycle import ModelLifecycleError
    from ashare.paper_trading.service import create_account
    from ashare.web import paper_account_nav_history_api

    account_id = create_account("nav-history-fail-closed", "10000")["account_id"]
    trade_day = now_shanghai_naive().date()
    with SessionLocal() as session, session.begin():
        session.add(TradeCalendar(
            market="cn", trade_date=trade_day, is_open=1, source="test",
        ))

    monkeypatch.setattr(
        model_lifecycle_nav,
        "reconstruct_daily_nav",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ModelLifecycleError("缺少质量通过的真实行情")
        ),
    )

    with pytest.raises(HTTPException) as error:
        paper_account_nav_history_api(
            account_id,
            start_date=trade_day,
            end_date=trade_day,
            limit=252,
            user=None,
        )
    assert error.value.status_code == 409
    assert "已停止返回部分曲线" in error.value.detail

