import json

import pytest

from ashare.ml.artifact_store import load_model_artifact, store_model_artifact
from ashare.ml.model_lifecycle import ModelLifecycleError


def _model(**overrides):
    value = {
        "owner_id": "account-123",
        "stock_pool_id": "0123456789abcdef",
        "model_version": "model-v1",
        "horizon": 5,
        "stock_pool": ["sh.600000"],
    }
    value.update(overrides)
    return value


def test_store_and_load_immutable_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK1_MODEL_DIR", str(tmp_path / "models"))
    path, digest, artifact_version = store_model_artifact(
        _model(), owner_id="account-123", pool_id="0123456789abcdef", horizon_days=5,
    )
    stored = load_model_artifact(path, digest)
    assert {key: value for key, value in stored.items() if key != "artifact_version"} == _model()
    assert stored["artifact_version"] == artifact_version
    assert path.is_file()


def test_store_identical_model_version_is_an_idempotent_replay(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK1_MODEL_DIR", str(tmp_path / "models"))
    kwargs = {"owner_id": "account-123", "pool_id": "0123456789abcdef", "horizon_days": 5}
    first = store_model_artifact(_model(), **kwargs)
    second = store_model_artifact(_model(), **kwargs)
    assert second == first


def test_store_refuses_different_payload_under_existing_version(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK1_MODEL_DIR", str(tmp_path / "models"))
    kwargs = {"owner_id": "account-123", "pool_id": "0123456789abcdef", "horizon_days": 5}
    _, _, version = store_model_artifact(_model(), **kwargs)
    with pytest.raises(ModelLifecycleError, match="内容不同"):
        store_model_artifact(_model(artifact_version=version, deployment_params={"top_n": 5}), **kwargs)


def test_store_rejects_identity_mismatch(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK1_MODEL_DIR", str(tmp_path / "models"))
    with pytest.raises(ModelLifecycleError):
        store_model_artifact(
            _model(owner_id="other"), owner_id="account-123",
            pool_id="0123456789abcdef", horizon_days=5,
        )


def test_load_rejects_tampered_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK1_MODEL_DIR", str(tmp_path / "models"))
    path, digest, _ = store_model_artifact(
        _model(), owner_id="account-123", pool_id="0123456789abcdef", horizon_days=5,
    )
    path.write_text(json.dumps(_model(model_version="tampered")), encoding="utf-8")
    with pytest.raises(ModelLifecycleError, match="SHA-256"):
        load_model_artifact(path, digest)
