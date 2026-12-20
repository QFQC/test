from decimal import Decimal

import ashare.auth.service as auth_service
import ashare.paper_trading.service as paper_service
from ashare.web import PaperAccountCreateRequest, create_paper_account_api


def test_create_paper_account_claims_returned_account_id(monkeypatch):
    claimed = []
    monkeypatch.setattr(
        paper_service,
        "create_account",
        lambda name, initial_cash: {"account_id": "paper-123", "name": name},
    )
    monkeypatch.setattr(
        auth_service,
        "claim_paper_account",
        lambda **kwargs: claimed.append(kwargs),
    )

    result = create_paper_account_api(
        PaperAccountCreateRequest(name="My strategy", initial_cash=Decimal("10000")),
        user={"id": "user-123"},
    )

    assert result["account_id"] == "paper-123"
    assert claimed == [{"account_id": "paper-123", "user_id": "user-123"}]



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

