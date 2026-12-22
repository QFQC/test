from fastapi import HTTPException
import pytest

from ashare.strategies import strategy_version_service as service
from ashare.strategies.strategy_version_api import build_router


def test_strategy_config_is_normalized_and_fingerprinted():
    params, canonical, digest = service._validate_config(
        "short_momentum_breakout",
        {"lookback": 30, "volume_period": 5, "min_volume_ratio": 1.2,
         "top_n": 10, "min_breakout_pct": 0.01},
    )
    assert params["lookback"] == 30
    assert '"lookback":30' in canonical
    assert len(digest) == 64


@pytest.mark.parametrize("params", [
    {"lookback": True},
    {"lookback": -1},
    {"min_volume_ratio": float("nan")},
    {"unknown_parameter": 1},
])
def test_strategy_config_rejects_invalid_or_nonfinite_parameters(params):
    with pytest.raises(service.StrategyVersionError):
        service._validate_config("short_momentum_breakout", params)


def test_strategy_config_rejects_unknown_template():
    with pytest.raises(service.StrategyVersionError, match="模板不存在"):
        service._validate_config("not_registered", {})


def test_strategy_config_rejects_oversized_payload():
    with pytest.raises(service.StrategyVersionError):
        service._validate_config("short_momentum_breakout", {"min_breakout_pct": "x" * 33000})


def test_strategy_api_exposes_owner_scoped_editor_and_version_routes():
    router = build_router(lambda: {"id": "owner-a"})
    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/api/v1/strategies/templates", ("GET",)) in paths
    assert ("/api/v1/strategies", ("GET",)) in paths
    assert ("/api/v1/strategies", ("POST",)) in paths
    assert ("/api/v1/strategies/{strategy_id}/versions", ("GET",)) in paths
    assert ("/api/v1/strategies/{strategy_id}/versions", ("POST",)) in paths
    assert ("/api/v1/strategies/{strategy_id}/versions/{version_number}", ("GET",)) in paths
    assert ("/api/v1/strategies/{strategy_id}/copy", ("POST",)) in paths
    assert ("/api/v1/strategies/{strategy_id}", ("PATCH",)) in paths
    assert ("/api/v1/strategies/{strategy_id}", ("DELETE",)) in paths


def test_strategy_api_rejects_unknown_payload_fields():
    from pydantic import ValidationError
    from ashare.strategies.strategy_version_api import StrategyCreate
    with pytest.raises(ValidationError):
        StrategyCreate(name="My strategy", strategy_key="short_momentum_breakout",
                       params={}, unexpected=True)
