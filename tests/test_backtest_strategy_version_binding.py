from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ashare.backtest.models import BacktestConfig
from ashare import web


def _config():
    return BacktestConfig(
        start_date=__import__("datetime").date(2026, 1, 1),
        end_date=__import__("datetime").date(2026, 2, 1),
        strategy_name="short_momentum_breakout",
        strategy_params={},
        codes=["sh600000"],
    )


def _request(**overrides):
    values = {
        "strategy_definition_id": "strategy-uuid",
        "strategy_version_number": 3,
        "strategy_params": {},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_backtest_binds_owner_scoped_immutable_strategy_snapshot(monkeypatch):
    snapshot = {
        "id": "strategy-uuid",
        "version_number": 3,
        "strategy_key": "short_momentum_breakout",
        "config_sha256": "a" * 64,
        "params": {"lookback": 30, "volume_period": 5, "min_volume_ratio": 1.5,
                   "top_n": 10, "min_breakout_pct": 0.01},
    }
    calls = []
    monkeypatch.setattr(
        "ashare.strategies.strategy_version_service.get_version",
        lambda owner, strategy_id, version: calls.append((owner, strategy_id, version)) or snapshot,
    )
    config = _config()

    web._bind_saved_strategy_version(
        config, _request(), {"id": "owner-a"}
    )

    assert calls == [("owner-a", "strategy-uuid", 3)]
    assert config.strategy_params == snapshot["params"]
    assert config.strategy_version_ref == {
        "strategy_definition_id": "strategy-uuid",
        "strategy_version_number": 3,
        "strategy_key": "short_momentum_breakout",
        "config_sha256": "a" * 64,
    }


def test_backtest_rejects_partial_strategy_version_identity():
    with pytest.raises(HTTPException) as error:
        web._bind_saved_strategy_version(
            _config(), _request(strategy_version_number=None), {"id": "owner-a"}
        )
    assert error.value.status_code == 422


def test_backtest_rejects_strategy_version_type_mismatch(monkeypatch):
    monkeypatch.setattr(
        "ashare.strategies.strategy_version_service.get_version",
        lambda *_args: {
            "id": "strategy-uuid", "version_number": 1,
            "strategy_key": "short_ma_alignment", "config_sha256": "b" * 64,
            "params": {},
        },
    )
    with pytest.raises(HTTPException) as error:
        web._bind_saved_strategy_version(
            _config(), _request(strategy_version_number=1), {"id": "owner-a"}
        )
    assert error.value.status_code == 422


def test_backtest_rejects_parameter_override_of_saved_version(monkeypatch):
    monkeypatch.setattr(
        "ashare.strategies.strategy_version_service.get_version",
        lambda *_args: {
            "id": "strategy-uuid", "version_number": 1,
            "strategy_key": "short_momentum_breakout", "config_sha256": "c" * 64,
            "params": {"lookback": 20},
        },
    )
    with pytest.raises(HTTPException) as error:
        config = _config()
        config.strategy_params = {"lookback": 40}
        web._bind_saved_strategy_version(
            config, _request(strategy_params={"lookback": 40}), {"id": "owner-a"}
        )
    assert error.value.status_code == 422
