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
