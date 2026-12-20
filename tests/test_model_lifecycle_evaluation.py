import pytest

from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.model_lifecycle_evaluation import evaluation_from_walk_forward


def _result(**overrides):
    value = {
        "method": "walk_forward",
        "data_quality_passed": True,
        "point_in_time_fundamentals": True,
        "all_folds_successful": True,
        "fold_count": 4,
        "oos_compounded_return_complete": True,
        "oos_compounded_return": 0.20,
        "oos_closed_trade_count": 42,
        "folds": [
            {"status": "ok", "test_metrics": {
                "max_drawdown": 0.12, "total_return": 0.05,
            }}
            for _ in range(4)
        ],
        "oos_fold_metric_summary": {
            "sharpe_ratio": {"median": 1.2, "observations": 4},
            "max_drawdown": {"median": 0.12, "observations": 4},
            "total_return": {"median": 0.15, "observations": 4},
            "win_rate": {"median": 0.55, "observations": 4},
            "profit_loss_ratio": {"median": 1.4, "observations": 4},
        },
    }
    value.update(overrides)
    return value


def test_walk_forward_result_converts_to_promotion_evidence():
    result = evaluation_from_walk_forward(
        _result(), data_quality_passed=True,
        point_in_time_fundamentals=True, costs_included=True,
        pipeline_fingerprint="a" * 64,
    )
    assert result["evaluation_scope"] == "walk_forward_oos"
    assert result["closed_trades"] == 42
    assert result["sharpe_ratio"] == 1.2
    assert result["net_return"] == 0.20
    assert result["pipeline_fingerprint"] == "a" * 64


@pytest.mark.parametrize("overrides", [
    {"all_folds_successful": False},
    {"fold_count": 2},
    {"oos_compounded_return_complete": False},
    {"oos_closed_trade_count": 29},
    {"oos_fold_metric_summary": {}},
])
def test_incomplete_walk_forward_result_is_rejected(overrides):
    with pytest.raises(ModelLifecycleError):
        evaluation_from_walk_forward(
            _result(**overrides), data_quality_passed=True,
            point_in_time_fundamentals=True, costs_included=True,
            pipeline_fingerprint="a" * 64,
        )


def test_provenance_failures_remain_fail_closed():
    with pytest.raises(ModelLifecycleError, match="可信行情质量或 PIT 财务数据证明"):
        evaluation_from_walk_forward(
            _result(), data_quality_passed=False,
            point_in_time_fundamentals=True, costs_included=True,
            pipeline_fingerprint="a" * 64,
        )


def test_worst_walk_forward_fold_drawdown_cannot_be_hidden_by_median():
    from ashare.ml.model_lifecycle import validate_candidate_evaluation

    folds = [
        {"status": "ok", "test_metrics": {"max_drawdown": 0.10, "total_return": 0.08}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.12, "total_return": 0.06}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.13, "total_return": 0.04}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.36, "total_return": 0.02}},
    ]
    evidence = evaluation_from_walk_forward(
        _result(folds=folds), data_quality_passed=True,
        point_in_time_fundamentals=True, costs_included=True,
        pipeline_fingerprint="a" * 64,
    )
    assert evidence["max_drawdown"] == 0.36
    with pytest.raises(ModelLifecycleError):
        validate_candidate_evaluation(evidence, evidence["closed_trades"])


def test_negative_compounded_oos_return_cannot_be_hidden_by_positive_fold_median():
    from ashare.ml.model_lifecycle import validate_candidate_evaluation

    evidence = evaluation_from_walk_forward(
        _result(oos_compounded_return=-0.08), data_quality_passed=True,
        point_in_time_fundamentals=True, costs_included=True,
        pipeline_fingerprint="a" * 64,
    )
    assert evidence["net_return"] == -0.08
    with pytest.raises(ModelLifecycleError):
        validate_candidate_evaluation(evidence, evidence["closed_trades"])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("data_quality_passed", False),
        ("point_in_time_fundamentals", False),
    ],
)
def test_walk_forward_promotion_rejects_unverified_data_provenance(field, value):
    with pytest.raises(ModelLifecycleError, match="可信行情质量或 PIT 财务数据证明"):
        evaluation_from_walk_forward(
            _result(**{field: value}),
            data_quality_passed=True,
            point_in_time_fundamentals=True,
            costs_included=True,
            pipeline_fingerprint="a" * 64,
        )


def test_walk_forward_evidence_binds_fixed_deployment_parameters_and_policy():
    from ashare.ml.model_lifecycle_evaluation import evaluation_from_walk_forward

    deployment = {"top_n": 10, "min_probability": 0.55}
    evidence = evaluation_from_walk_forward(
        _result(),
        data_quality_passed=True,
        point_in_time_fundamentals=True,
        costs_included=True,
        pipeline_fingerprint="a" * 64,
        deployment_params=deployment,
        deployment_policy="median_of_successful_walk_forward_fold_params",
    )

    assert evidence["deployment_params"] == deployment
    assert evidence["deployment_policy"] == "median_of_successful_walk_forward_fold_params"


def test_walk_forward_promotion_rejects_unstable_fold_returns():
    from ashare.ml.model_lifecycle import validate_candidate_evaluation

    folds = [
        {"status": "ok", "test_metrics": {"max_drawdown": 0.10, "total_return": 0.12}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.11, "total_return": 0.08}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.09, "total_return": -0.06}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.12, "total_return": -0.03}},
    ]
    evidence = evaluation_from_walk_forward(
        _result(folds=folds), data_quality_passed=True,
        point_in_time_fundamentals=True, costs_included=True,
        pipeline_fingerprint="a" * 64,
    )
    assert evidence["positive_fold_ratio"] == 0.5
    with pytest.raises(ModelLifecycleError, match="稳定性"):
        validate_candidate_evaluation(evidence, evidence["closed_trades"])


def test_walk_forward_promotion_records_positive_fold_stability_ratio():
    folds = [
        {"status": "ok", "test_metrics": {"max_drawdown": 0.10, "total_return": 0.12}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.11, "total_return": 0.08}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.09, "total_return": -0.06}},
        {"status": "ok", "test_metrics": {"max_drawdown": 0.12, "total_return": 0.03}},
    ]
    evidence = evaluation_from_walk_forward(
        _result(folds=folds), data_quality_passed=True,
        point_in_time_fundamentals=True, costs_included=True,
        pipeline_fingerprint="a" * 64,
    )
    assert evidence["positive_fold_ratio"] == 0.75
    assert evidence["positive_fold_ratio"] >= 2 / 3


def test_candidate_evaluation_rejects_out_of_range_stability_ratio():
    from ashare.ml.model_lifecycle import validate_candidate_evaluation

    with pytest.raises(ModelLifecycleError, match="稳定性"):
        validate_candidate_evaluation(
            {
                "evaluation_scope": "walk_forward_oos",
                "data_quality_passed": True,
                "point_in_time_fundamentals": True,
                "fold_count": 4,
                "sharpe_ratio": 1.0,
                "max_drawdown": 0.1,
                "net_return": 0.1,
                "win_rate": 0.55,
                "profit_loss_ratio": 1.2,
                "positive_fold_ratio": 1.01,
                "costs_included": True,
                "pipeline_fingerprint": "a" * 64,
            },
            40,
        )
