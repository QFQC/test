from datetime import date

import pytest

from ashare.ml.api import (
    StockPoolModelOptimizeRequest,
    StockPoolRolloutAccountRequest,
)


def test_stock_pool_walk_forward_request_accepts_bounded_search():
    payload = StockPoolModelOptimizeRequest(
        pool_id="a" * 16,
        start_date=date(2023, 1, 1),
        end_date=date(2026, 12, 20),
        parameter_space={
            "min_probability": [0.5, 0.55, 0.6],
            "top_n": [5, 10],
        },
        max_combinations=6,
        step_days=180,
    )
    assert payload.validated_parameter_space()["top_n"] == [5, 10]


def test_stock_pool_walk_forward_request_rejects_unbounded_or_unknown_parameters():
    payload = StockPoolModelOptimizeRequest(
        pool_id="a" * 16,
        start_date=date(2023, 1, 1),
        end_date=date(2026, 12, 20),
        parameter_space={"strategy_name": ["other"]},
    )
    with pytest.raises(ValueError, match="仅允许优化"):
        payload.validated_parameter_space()

    too_many_folds = StockPoolModelOptimizeRequest(
        pool_id="a" * 16,
        start_date=date(2010, 1, 1),
        end_date=date(2026, 12, 20),
        step_days=63,
    )
    with pytest.raises(ValueError, match="资源上限"):
        too_many_folds.validated_parameter_space()



def test_rollout_account_binding_request_is_scoped_and_validated():
    payload = StockPoolRolloutAccountRequest(
        pool_id="a" * 16, horizon=10, account_id="paper-account-123",
    )
    assert payload.pool_id == "a" * 16
    assert payload.horizon == 10
    with pytest.raises(Exception):
        StockPoolRolloutAccountRequest(
            pool_id="a" * 15, horizon=10, account_id="paper-account-123",
        )
