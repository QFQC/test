from decimal import Decimal

import pytest

from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.model_lifecycle_execution import build_rollout_order_plan


def test_rollout_plan_buys_selected_stocks_and_sells_removed_stocks():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}, {"code": "sz000001"}],
        positions=[
            {"code": "sh600001", "quantity": 100, "sellable_quantity": 100},
            {"code": "sh600000", "quantity": 100, "sellable_quantity": 100},
        ],
        prices={"sh600000": "10", "sz000001": "20", "sh600001": "8"},
        equity="100000", available_cash="80000", top_n=2,
    )
    assert any(item["code"] == "sh600001" and item["side"] == "sell" for item in plan)
    buys = [item for item in plan if item["side"] == "buy"]
    assert {item["code"] for item in buys} == {"sh600000", "sz000001"}
    assert all(item["quantity"] % 100 == 0 for item in buys)


def test_rollout_plan_caps_buys_to_available_cash():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}], positions=[],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="1000", top_n=1,
    )
    assert plan == []


def test_rollout_plan_fails_closed_when_any_held_code_lacks_price():
    with pytest.raises(ModelLifecycleError, match="收盘价"):
        build_rollout_order_plan(
            recommendations=[{"code": "sh600000"}],
            positions=[{"code": "sh600001", "quantity": 100, "sellable_quantity": 100}],
            prices={"sh600000": "10"}, equity="10000",
            available_cash="10000", top_n=1,
        )


def test_rollout_plan_accounts_for_minimum_commission_transfer_and_slippage():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}], positions=[],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="1006.00", top_n=1,
    )
    assert plan == []
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}], positions=[],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="1006.02", top_n=1,
    )
    assert len(plan) == 1
    assert plan[0]["quantity"] == 100


def test_rollout_plan_caps_single_stock_weight_at_twenty_percent():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}], positions=[],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="100000", top_n=1,
    )
    assert len(plan) == 1
    assert plan[0]["quantity"] == 2000


def test_rollout_plan_trims_overweight_selected_position():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}],
        positions=[{"code": "sh600000", "quantity": 5000, "sellable_quantity": 3000}],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="50000", top_n=1,
    )
    assert plan == [{
        "code": "sh600000", "side": "sell", "quantity": 3000,
        "limit_price": Decimal("10"),
    }]


def _candidate_artifact():
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint

    return {
        "owner_id": "owner-1",
        "stock_pool_id": "a" * 16,
        "horizon": 5,
        "minimum_samples": 1000,
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(
            horizon=5, minimum_samples=1000,
            data_source="baostock", adjust_type="qfq",
        ),
        "model_version": "probability-v1",
        "coefficients": [0.1, 0.2],
    }


def test_shadow_execution_uses_exact_oos_validated_candidate_artifact():
    from ashare.ml.model_lifecycle_execution import _verified_candidate_artifact

    candidate = _candidate_artifact()
    resolved = _verified_candidate_artifact(
        candidate, owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, source="baostock", adjust_type="qfq",
    )
    assert resolved is candidate
    assert resolved["coefficients"] == [0.1, 0.2]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("owner_id", "another-owner"),
        ("stock_pool_id", "b" * 16),
        ("horizon", 10),
        ("pipeline_fingerprint", "0" * 64),
        ("minimum_samples", True),
    ],
)
def test_shadow_execution_rejects_candidate_artifact_contract_mismatch(field, value):
    from ashare.ml.model_lifecycle_execution import _verified_candidate_artifact

    candidate = _candidate_artifact()
    candidate[field] = value
    with pytest.raises(ModelLifecycleError):
        _verified_candidate_artifact(
            candidate, owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, source="baostock", adjust_type="qfq",
        )
