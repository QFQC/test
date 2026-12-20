import pytest

from ashare.ml.model_lifecycle_monitor import assess_rollout_execution


def test_rollout_execution_requires_active_bound_account():
    healthy, reason = assess_rollout_execution(
        account_status=None, order_count=0, rejected_count=0,
        fill_count=0, invalid_fee_count=0,
    )
    assert not healthy
    assert "账户" in reason


def test_rollout_execution_rejects_high_order_rejection_rate():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=20, rejected_count=6,
        fill_count=14, invalid_fee_count=0,
    )
    assert not healthy
    assert "拒绝率" in reason


def test_rollout_execution_rejects_invalid_fill_fees():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=12, rejected_count=0,
        fill_count=12, invalid_fee_count=1,
    )
    assert not healthy
    assert "费用" in reason


def test_rollout_execution_does_not_infer_profitability_from_fills():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=12, rejected_count=1,
        fill_count=11, invalid_fee_count=0,
    )
    assert healthy
    assert "完整性" in reason


def test_rollout_execution_rejects_unattributed_orders():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=4, rejected_count=0,
        fill_count=3, invalid_fee_count=0, unattributed_order_count=1,
    )
    assert not healthy
    assert "未标记" in reason


def test_rollout_execution_rejects_cash_flows_that_distort_nav():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=4, rejected_count=0,
        fill_count=3, invalid_fee_count=0, cash_movement_count=1,
    )
    assert not healthy
    assert "资金存取" in reason
