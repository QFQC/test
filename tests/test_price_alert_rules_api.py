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



def test_mark_price_alert_read_accepts_already_read_owned_event(monkeypatch):
    from datetime import datetime
    from ashare.data import price_alert_rules_api as api

    class Result:
        def __init__(self, rowcount=0, value=9):
            self.rowcount, self.value = rowcount, value
        def scalar_one_or_none(self): return self.value

    class Session:
        def __init__(self): self.calls = []
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, statement, params=None):
            self.calls.append((str(statement), params or {}))
            return Result(rowcount=0, value=9)
        def commit(self): pass

    session = Session()
    monkeypatch.setattr(api, "SessionLocal", lambda: session)
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 9, 0))
    router = build_router(lambda: {"id": "owner-a"})
    endpoint = next(route.endpoint for route in router.routes
                    if route.path.endswith("/events/{event_id}/read"))

    assert endpoint(event_id=9, user={"id": "owner-a"}) == {"event_id": 9, "is_read": True}
    assert len(session.calls) == 2
    assert session.calls[0][0].lstrip().startswith("UPDATE")
    assert "owner_id=:owner" in session.calls[0][0]
    assert "SELECT id FROM stock_price_alert_events" in session.calls[1][0]


def test_mark_price_alert_read_returns_not_found_for_foreign_or_missing_event(monkeypatch):
    from datetime import datetime
    from fastapi import HTTPException
    from ashare.data import price_alert_rules_api as api

    class Result:
        rowcount = 0
        def scalar_one_or_none(self): return None

    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, statement, params=None): return Result()
        def commit(self): raise AssertionError("missing event must not commit")

    monkeypatch.setattr(api, "SessionLocal", Session)
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 9, 0))
    router = build_router(lambda: {"id": "owner-a"})
    endpoint = next(route.endpoint for route in router.routes
                    if route.path.endswith("/events/{event_id}/read"))

    try:
        endpoint(event_id=99, user={"id": "owner-a"})
    except HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("missing or foreign-owned event must return 404")


@pytest.mark.parametrize("source", ["baostock\ninjected", "baostock\tvalue", "baostock\u0085value", "baostock\u009fvalue"])
def test_create_price_rule_rejects_unicode_control_characters_in_source_before_database(
    monkeypatch, source,
):
    from fastapi import HTTPException
    from ashare.data import price_alert_rules_api as api

    monkeypatch.setattr(
        api, "SessionLocal",
        lambda: pytest.fail("invalid source must be rejected before database access"),
    )
    router = build_router(lambda: {"id": "owner-a"})
    endpoint = next(
        route.endpoint for route in router.routes
        if route.path == "/api/v1/research/alerts/price-rules"
        and "POST" in (route.methods or set())
    )

    with pytest.raises(HTTPException) as error:
        endpoint(
            PriceRuleCreate(
                code="sh600000", direction="above",
                target_price=Decimal("10"), source=source,
            ),
            user={"id": "owner-a"},
        )
    assert error.value.status_code == 422
    assert "控制字符" in error.value.detail


def test_create_price_rule_rejects_unencodable_unicode_source_before_database(monkeypatch):
    from fastapi import HTTPException
    from ashare.data import price_alert_rules_api as api

    monkeypatch.setattr(
        api, "SessionLocal",
        lambda: pytest.fail("invalid Unicode source must be rejected before database access"),
    )
    router = build_router(lambda: {"id": "owner-a"})
    endpoint = next(
        route.endpoint for route in router.routes
        if route.path == "/api/v1/research/alerts/price-rules"
        and "POST" in (route.methods or set())
    )

    with pytest.raises(HTTPException) as error:
        endpoint(
            PriceRuleCreate(
                code="sh600000", direction="above",
                target_price=Decimal("10"), source="\ud800",
            ),
            user={"id": "owner-a"},
        )
    assert error.value.status_code == 422
    assert "无效 Unicode" in error.value.detail


@pytest.mark.parametrize("code", ["sh１２３４５６", "sh١٢٣٤٥٦"])
def test_create_price_rule_rejects_non_ascii_stock_code_before_database(monkeypatch, code):
    from fastapi import HTTPException
    from ashare.data import price_alert_rules_api as api

    monkeypatch.setattr(
        api, "SessionLocal",
        lambda: pytest.fail("invalid stock code must be rejected before database access"),
    )
    router = build_router(lambda: {"id": "owner-a"})
    endpoint = next(
        route.endpoint for route in router.routes
        if route.path == "/api/v1/research/alerts/price-rules"
        and "POST" in (route.methods or set())
    )

    with pytest.raises(HTTPException) as error:
        endpoint(
            PriceRuleCreate(
                code=code, direction="above",
                target_price=Decimal("10"),
            ),
            user={"id": "owner-a"},
        )
    assert error.value.status_code == 422
    assert "股票代码" in error.value.detail
