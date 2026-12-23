from unittest.mock import Mock

import pytest

from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.model_lifecycle_runtime import load_champion_model, load_shadow_candidate_model


class _Rows:
    def __init__(self, value):
        self.value = value

    def one_or_none(self):
        return self.value


class _Result:
    def __init__(self, value):
        self.value = value

    def mappings(self):
        return _Rows(self.value)


def _pipeline_fields():
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint
    return {
        "minimum_samples": 100,
        "data_source": "baostock",
        "adjust_type": "qfq",
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(
            horizon=5, minimum_samples=100, data_source="baostock", adjust_type="qfq",
        ),
    }


def test_missing_lifecycle_row_allows_legacy_compatibility():
    session = Mock()
    session.execute.return_value = _Result(None)
    assert load_champion_model(
        session, owner_id="account-1", pool_id="0123456789abcdef", horizon_days=5,
    ) is None


@pytest.mark.parametrize("lifecycle", [
    {"champion_version_id": None, "rollout_state": "inactive"},
    {"champion_version_id": None, "rollout_state": "shadow"},
])
def test_existing_lifecycle_without_active_champion_fails_closed(lifecycle):
    session = Mock()
    session.execute.return_value = _Result(lifecycle)
    with pytest.raises(ModelLifecycleError, match="尚无可用冠军"):
        load_champion_model(
            session, owner_id="account-1", pool_id="0123456789abcdef", horizon_days=5,
        )


def test_missing_champion_version_fails_closed():
    session = Mock()
    session.execute.side_effect = [
        _Result({"champion_version_id": 7, "rollout_state": "active"}),
        _Result(None),
    ]
    with pytest.raises(ModelLifecycleError, match="版本记录不存在"):
        load_champion_model(
            session, owner_id="account-1", pool_id="0123456789abcdef", horizon_days=5,
        )


def test_champion_owner_pool_horizon_and_state_are_checked():
    session = Mock()
    session.execute.side_effect = [
        _Result({"champion_version_id": 7, "rollout_state": "active"}),
        _Result({
            "owner_id": "other-account", "pool_id": "0123456789abcdef",
            "horizon_days": 5, "model_version": "v1",
            "artifact_path": "/tmp/model.json", "artifact_sha256": "a" * 64,
            "state": "champion",
        }),
    ]
    with pytest.raises(ModelLifecycleError, match="账户、股票池或状态"):
        load_champion_model(
            session, owner_id="account-1", pool_id="0123456789abcdef", horizon_days=5,
        )

def test_active_champion_loads_verified_immutable_artifact(monkeypatch):
    import ashare.ml.model_lifecycle_runtime as runtime
    from ashare.ml.stock_pool_pipeline import stock_pool_id

    pool_id = stock_pool_id(["sh600000"], "account-1")
    session = Mock()
    session.execute.side_effect = [
        _Result({"champion_version_id": 9, "rollout_state": "active"}),
        _Result({
            "owner_id": "account-1", "pool_id": pool_id,
            "horizon_days": 5, "model_version": "model-v1-a1b2c3d4e5f60718",
            "artifact_path": "/models/champion.json", "artifact_sha256": "b" * 64,
            "state": "champion",
        }),
    ]
    expected = {
        "owner_id": "account-1",
        "stock_pool_id": pool_id,
        "stock_pool": ["sh600000"],
        **_pipeline_fields(),
        "horizon": 5,
        "artifact_version": "model-v1-a1b2c3d4e5f60718",
        "model_version": "model-v1",
    }
    loader = Mock(return_value=expected)
    monkeypatch.setattr(runtime, "load_model_artifact", loader)

    result = load_champion_model(
        session, owner_id="account-1", pool_id=pool_id, horizon_days=5,
    )

    assert result is expected
    loader.assert_called_once_with("/models/champion.json", "b" * 64)



def test_shadow_candidate_loads_only_scoped_candidate_artifact(monkeypatch):
    import ashare.ml.model_lifecycle_runtime as runtime
    from ashare.ml.stock_pool_pipeline import stock_pool_id

    pool_id = stock_pool_id(["sh600000"], "account-1")
    session = Mock()
    session.execute.side_effect = [
        _Result({"candidate_version_id": 12, "rollout_state": "shadow"}),
        _Result({
            "owner_id": "account-1", "pool_id": pool_id,
            "horizon_days": 5, "model_version": "candidate-v1",
            "artifact_path": "/models/candidate.json", "artifact_sha256": "c" * 64,
            "state": "candidate",
        }),
    ]
    model = {
        "owner_id": "account-1", "stock_pool_id": pool_id,
        "stock_pool": ["sh600000"],
        **_pipeline_fields(),
        "horizon": 5, "artifact_version": "candidate-v1",
        "deployment_params": {"min_probability": 0.55, "top_n": 10},
    }
    monkeypatch.setattr(runtime, "load_model_artifact", Mock(return_value=model))
    result = load_shadow_candidate_model(
        session, owner_id="account-1", pool_id=pool_id, horizon_days=5,
    )
    assert result["_candidate_version_id"] == 12
    assert result["deployment_params"]["top_n"] == 10


def test_existing_champion_remains_served_during_shadow_rollout(monkeypatch):
    import ashare.ml.model_lifecycle_runtime as runtime
    from ashare.ml.stock_pool_pipeline import stock_pool_id

    pool_id = stock_pool_id(["sh600000"], "account-1")
    session = Mock()
    session.execute.side_effect = [
        _Result({"champion_version_id": 7, "rollout_state": "shadow"}),
        _Result({
            "owner_id": "account-1", "pool_id": pool_id,
            "horizon_days": 5, "model_version": "champion-v1",
            "artifact_path": "/models/champion.json", "artifact_sha256": "d" * 64,
            "state": "champion",
        }),
    ]
    champion = {
        "owner_id": "account-1", "stock_pool_id": pool_id,
        "stock_pool": ["sh600000"],
        **_pipeline_fields(),
        "horizon": 5, "artifact_version": "champion-v1",
    }
    monkeypatch.setattr(runtime, "load_model_artifact", Mock(return_value=champion))
    assert load_champion_model(
        session, owner_id="account-1", pool_id=pool_id, horizon_days=5,
    ) is champion


def test_champion_artifact_stock_pool_contents_must_match_lifecycle_scope(monkeypatch):
    import ashare.ml.model_lifecycle_runtime as runtime

    session = Mock()
    session.execute.side_effect = [
        _Result({"champion_version_id": 9, "rollout_state": "active"}),
        _Result({
            "owner_id": "account-1", "pool_id": "0123456789abcdef",
            "horizon_days": 5, "model_version": "model-v1",
            "artifact_path": "/models/champion.json", "artifact_sha256": "b" * 64,
            "state": "champion",
        }),
    ]
    monkeypatch.setattr(runtime, "load_model_artifact", Mock(return_value={
        "owner_id": "account-1",
        "stock_pool_id": "0123456789abcdef",
        "stock_pool": ["sh600000"],
        "horizon": 5,
        "artifact_version": "model-v1",
    }))

    with pytest.raises(ModelLifecycleError, match="股票池内容"):
        load_champion_model(
            session, owner_id="account-1",
            pool_id="0123456789abcdef", horizon_days=5,
        )


@pytest.mark.parametrize("deployment_params", [
    [],
    {"min_probability": -0.01, "top_n": 10},
    {"min_probability": 1.01, "top_n": 10},
    {"min_probability": float("nan"), "top_n": 10},
    {"min_probability": 0.5, "top_n": 0},
    {"min_probability": 0.5, "top_n": 1001},
    {"min_probability": True, "top_n": 10},
    {"min_probability": 0.5, "top_n": True},
])
def test_champion_artifact_rejects_invalid_deployment_parameters(monkeypatch, deployment_params):
    import ashare.ml.model_lifecycle_runtime as runtime
    from ashare.ml.stock_pool_pipeline import stock_pool_id

    pool_id = stock_pool_id(["sh600000"], "account-1")
    session = Mock()
    session.execute.side_effect = [
        _Result({"champion_version_id": 9, "rollout_state": "active"}),
        _Result({
            "owner_id": "account-1", "pool_id": pool_id,
            "horizon_days": 5, "model_version": "model-v1",
            "artifact_path": "/models/champion.json", "artifact_sha256": "b" * 64,
            "state": "champion",
        }),
    ]
    monkeypatch.setattr(runtime, "load_model_artifact", Mock(return_value={
        "owner_id": "account-1", "stock_pool_id": pool_id,
        "stock_pool": ["sh600000"], **_pipeline_fields(), "horizon": 5,
        "artifact_version": "model-v1",
        "deployment_params": deployment_params,
    }))

    with pytest.raises(ModelLifecycleError, match="部署参数"):
        load_champion_model(
            session, owner_id="account-1", pool_id=pool_id, horizon_days=5,
        )


def test_champion_version_rejects_malformed_persisted_horizon():
    session = Mock()
    session.execute.side_effect = [
        _Result({"champion_version_id": 7, "rollout_state": "active"}),
        _Result({
            "owner_id": "account-1", "pool_id": "0123456789abcdef",
            "horizon_days": "5", "model_version": "v1",
            "artifact_path": "/tmp/model.json", "artifact_sha256": "a" * 64,
            "state": "champion",
        }),
    ]
    with pytest.raises(ModelLifecycleError, match="预测周期格式无效"):
        load_champion_model(
            session, owner_id="account-1", pool_id="0123456789abcdef", horizon_days=5,
        )


@pytest.mark.parametrize("horizon_days", [True, 0, 61, 5.0, "5"])
@pytest.mark.parametrize("loader", [load_champion_model, load_shadow_candidate_model])
def test_lifecycle_loader_rejects_invalid_horizon_before_database_access(horizon_days, loader):
    session = Mock()

    with pytest.raises(ModelLifecycleError, match="预测周期格式无效"):
        loader(
            session, owner_id="account-1",
            pool_id="0123456789abcdef", horizon_days=horizon_days,
        )

    session.execute.assert_not_called()


@pytest.mark.parametrize("artifact", [None, [], "not-an-object", 7])
def test_lifecycle_loader_rejects_non_object_model_artifact(monkeypatch, artifact):
    import ashare.ml.model_lifecycle_runtime as runtime

    session = Mock()
    session.execute.side_effect = [
        _Result({"champion_version_id": 9, "rollout_state": "active"}),
        _Result({
            "owner_id": "account-1", "pool_id": "0123456789abcdef",
            "horizon_days": 5, "model_version": "model-v1",
            "artifact_path": "/models/champion.json", "artifact_sha256": "b" * 64,
            "state": "champion",
        }),
    ]
    monkeypatch.setattr(runtime, "load_model_artifact", Mock(return_value=artifact))

    with pytest.raises(ModelLifecycleError, match="工件内容格式无效"):
        load_champion_model(
            session, owner_id="account-1",
            pool_id="0123456789abcdef", horizon_days=5,
        )
