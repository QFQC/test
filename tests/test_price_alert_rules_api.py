from decimal import Decimal

import pytest
from pydantic import ValidationError

from ashare.data.price_alert_rules_api import PriceRuleCreate, build_router


def test_price_rule_payload_rejects_invalid_direction_and_nonpositive_price():
    with pytest.raises(ValidationError):
        PriceRuleCreate(code="sh600000", direction="equal", target_price=Decimal("10"))
    with pytest.raises(ValidationError):
        PriceRuleCreate(code="sh600000", direction="above", target_price=Decimal("0"))


def test_price_alert_router_exposes_owner_scoped_rule_and_event_routes():
    router = build_router(lambda: {"id": "test-user"})
    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/api/v1/research/alerts/price-rules", ("GET",)) in paths
    assert ("/api/v1/research/alerts/price-rules", ("POST",)) in paths
    assert ("/api/v1/research/alerts/price-rules/{rule_id}", ("DELETE",)) in paths
    assert ("/api/v1/research/alerts/price-rules/evaluate", ("POST",)) in paths
    assert ("/api/v1/research/alerts/price-rules/events", ("GET",)) in paths

def test_price_alert_router_exposes_account_scoped_inbox_read_routes():
    router = build_router(lambda: {"id": "test-user"})
    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/api/v1/research/alerts/price-rules/events/{event_id}/read", ("PATCH",)) in paths
    assert ("/api/v1/research/alerts/price-rules/events/read-all", ("POST",)) in paths


def test_mark_price_alert_read_is_owner_scoped_and_idempotent(monkeypatch):
    from datetime import datetime
    from ashare.data import price_alert_rules_api as api

    class Result:
        rowcount = 1
        def scalar_one_or_none(self):
            return 9

    class Session:
        def __init__(self):
            self.statements = []
            self.commits = 0
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params=None):
            self.statements.append((str(statement), params or {}))
            return Result()
        def commit(self):
            self.commits += 1

    session = Session()
    monkeypatch.setattr(api, "SessionLocal", lambda: session)
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 9, 0))
    router = build_router(lambda: {"id": "owner-a"})
    endpoint = next(route.endpoint for route in router.routes
                    if route.path.endswith("/events/{event_id}/read"))

    result = endpoint(event_id=9, user={"id": "owner-a"})

    assert result == {"event_id": 9, "is_read": True}
    assert session.commits == 1
    assert all(params.get("owner") == "owner-a" for _, params in session.statements)
    assert "COALESCE(read_at" in session.statements[-1][0]


def test_mark_all_price_alerts_read_is_owner_scoped(monkeypatch):
    from datetime import datetime
    from ashare.data import price_alert_rules_api as api

    class Result:
        rowcount = 4

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params=None):
            self.sql = str(statement)
            self.params = params or {}
            return Result()
        def commit(self):
            self.committed = True

    session = Session()
    monkeypatch.setattr(api, "SessionLocal", lambda: session)
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 9, 0))
    router = build_router(lambda: {"id": "owner-b"})
    endpoint = next(route.endpoint for route in router.routes
                    if route.path.endswith("/events/read-all"))

    result = endpoint(user={"id": "owner-b"})

    assert result == {"updated": 4, "is_read": True}
    assert session.params["owner"] == "owner-b"
    assert "owner_id=:owner AND is_read=0" in session.sql
    assert session.committed




def test_price_alert_router_exposes_owner_scoped_delivery_receipts():
    router = build_router(lambda: {"id": "test-user"})
    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/api/v1/research/alerts/price-rules/deliveries", ("GET",)) in paths


def test_delivery_receipt_list_is_owner_scoped_and_bounded(monkeypatch):
    from ashare.data import price_alert_rules_api as api

    class Result:
        def mappings(self):
            return self
        def all(self):
            return [{"id": 3, "owner_id": "owner-a", "channel": "in_app", "status": "delivered"}]

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params=None):
            self.sql = str(statement)
            self.params = params or {}
            return Result()

    session = Session()
    monkeypatch.setattr(api, "SessionLocal", lambda: session)
    router = build_router(lambda: {"id": "owner-a"})
    endpoint = next(route.endpoint for route in router.routes if route.path.endswith("/deliveries"))

    result = endpoint(limit=20, user={"id": "owner-a"})

    assert result["items"][0]["channel"] == "in_app"
    assert session.params == {"owner": "owner-a", "limit": 20}
    assert "JOIN stock_price_alert_events e ON e.id=d.event_id AND e.owner_id=d.owner_id" in session.sql
    assert "WHERE d.owner_id=:owner" in session.sql
