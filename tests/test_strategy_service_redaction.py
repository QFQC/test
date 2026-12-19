from types import SimpleNamespace

from ashare.strategies import strategy_service


def test_run_strategies_redacts_exception_message(monkeypatch):
    secret_message = "token=private-value database=/srv/private/stock.db"

    def fail_strategy(**_kwargs):
        raise RuntimeError(secret_message)

    monkeypatch.setattr(strategy_service, "run_strategy", fail_strategy)
    context = SimpleNamespace(
        signal_date="2026-12-18",
        execute_date="2026-12-21",
    )

    result = strategy_service.run_strategies(
        ["example"], context, apply_risk_filter=False
    )

    assert result["failed_count"] == 1
    assert result["errors"] == {
        "example": {"error_type": "RuntimeError"}
    }
    assert secret_message not in repr(result)
