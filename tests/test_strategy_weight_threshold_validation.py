import pytest

from ashare.strategies.position_sizing import (
    equal_weight,
    inverse_volatility_weight,
    normalize_target_weights,
)
from ashare.strategies.mid_multi_factor import MultiFactorStrategy


@pytest.mark.parametrize(
    "bad_limit",
    [True, False, float("nan"), float("inf"), float("-inf"), 0, -0.1, 1.1, "0.5"],
)
@pytest.mark.parametrize("parameter", ["max_position", "max_single_weight"])
def test_equal_weight_rejects_invalid_limits(parameter, bad_limit):
    kwargs = {parameter: bad_limit}
    with pytest.raises(ValueError, match=parameter):
        equal_weight(["sh600000"], **kwargs)


@pytest.mark.parametrize(
    "bad_limit",
    [True, False, float("nan"), float("inf"), float("-inf"), 0, -0.1, 1.1, "0.5"],
)
@pytest.mark.parametrize("parameter", ["max_position", "max_single_weight"])
def test_inverse_volatility_weight_rejects_invalid_limits(parameter, bad_limit):
    kwargs = {parameter: bad_limit}
    with pytest.raises(ValueError, match=parameter):
        inverse_volatility_weight({"sh600000": 0.2}, **kwargs)


@pytest.mark.parametrize(
    "bad_limit",
    [True, False, float("nan"), float("inf"), float("-inf"), 0, -0.1, 1.1, "0.5"],
)
def test_normalize_target_weights_rejects_invalid_portfolio_limit(bad_limit):
    with pytest.raises(ValueError, match="max_position"):
        normalize_target_weights({"sh600000": 0.2}, max_position=bad_limit)


@pytest.mark.parametrize("bad_value", [True, float("nan"), float("inf"), "0.5", -0.1, 1.1])
def test_multi_factor_strategy_rejects_invalid_coverage_threshold(bad_value):
    with pytest.raises(ValueError, match="min_factor_coverage"):
        MultiFactorStrategy(min_factor_coverage=bad_value)


@pytest.mark.parametrize("bad_value", [True, float("nan"), float("inf"), "0.5"])
def test_multi_factor_strategy_rejects_invalid_minimum_score(bad_value):
    with pytest.raises(ValueError, match="min_score"):
        MultiFactorStrategy(min_score=bad_value)


def test_equal_weight_validates_limits_even_when_candidate_list_is_empty():
    with pytest.raises(ValueError, match="max_position"):
        equal_weight([], max_position=float("nan"))
