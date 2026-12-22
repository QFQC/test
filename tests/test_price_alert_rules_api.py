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
