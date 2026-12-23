import hashlib
from types import SimpleNamespace

import pytest

from ashare.backtest.engine import (
    _capture_external_csv_inputs,
    _persist_external_input_artifact,
)
from ashare.backtest.models import BacktestError
from ashare.backtest.portable_inputs import MAX_INPUT_BYTES


def test_capture_external_csv_persists_exact_content_addressed_bytes(tmp_path):
    source = tmp_path / "factor.csv"
    raw = b"code,date,factor\\nsh600000,2026-01-01,1.5\\n"
    source.write_bytes(raw)
    config = SimpleNamespace(factor_data_path=str(source))
    snapshots, manifest = _capture_external_csv_inputs(
        config, artifact_root=tmp_path / "artifacts",
    )
    digest = hashlib.sha256(raw).hexdigest()
    assert snapshots["factor_data_path"] == raw
    assert manifest["factor_data_path"] == {
        "sha256": digest,
        "size_bytes": len(raw),
        "artifact_ref": f"external_inputs/{digest}.csv",
    }
    stored = tmp_path / "artifacts" / "external_inputs" / f"{digest}.csv"
    assert stored.read_bytes() == raw


def test_capture_external_csv_without_artifact_root_keeps_legacy_manifest_shape(tmp_path):
    source = tmp_path / "status.csv"
    raw = b"code,date,status\\nsh600000,2026-01-01,normal\\n"
    source.write_bytes(raw)
    snapshots, manifest = _capture_external_csv_inputs(
        SimpleNamespace(security_status_path=str(source)),
    )
    assert snapshots["security_status_path"] == raw
    assert set(manifest["security_status_path"]) == {"sha256", "size_bytes"}


def test_content_addressed_artifact_refuses_existing_corrupt_object(tmp_path):
    raw = b"immutable-input"
    digest = hashlib.sha256(raw).hexdigest()
    target = tmp_path / "external_inputs" / f"{digest}.csv"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"tampered")
    with pytest.raises(BacktestError, match="不一致"):
        _persist_external_input_artifact(tmp_path, raw, digest)


def test_capture_external_csv_fails_closed_for_missing_input(tmp_path):
    config = SimpleNamespace(factor_data_path=str(tmp_path / "missing.csv"))
    with pytest.raises(BacktestError, match="找不到回测输入文件"):
        _capture_external_csv_inputs(config, artifact_root=tmp_path / "artifacts")


def test_multi_strategy_runner_forwards_artifact_store(monkeypatch):
    from ashare.backtest import engine
    from ashare.backtest.multi_strategy import MultiStrategyConfig, StrategySpec

    config = SimpleNamespace()
    multi = MultiStrategyConfig([
        StrategySpec("first"), StrategySpec("second"),
    ])
    captured = {}

    def fake_run_backtest(actual_config, **kwargs):
        captured["config"] = actual_config
        captured.update(kwargs)
        return "result"

    monkeypatch.setattr(engine, "run_backtest", fake_run_backtest)
    artifact_dir = "task-store/artifacts"
    result = engine.run_multi_strategy_backtest(
        config, multi, external_input_artifact_dir=artifact_dir,
    )
    assert result == "result"
    assert captured["external_input_artifact_dir"] == artifact_dir
    assert captured["multi_strategy_config"] is multi

def test_content_addressed_verification_rejects_symlink_without_following_it(tmp_path):
    from ashare.backtest.portable_inputs import _matches_content_addressed_file

    raw = b"immutable-input"
    digest = hashlib.sha256(raw).hexdigest()
    target = tmp_path / "real.csv"
    target.write_bytes(raw)
    link = tmp_path / f"{digest}.csv"
    link.symlink_to(target)

    assert _matches_content_addressed_file(link, len(raw), digest) is False


def test_content_addressed_verification_rejects_non_regular_file(tmp_path):
    from ashare.backtest.portable_inputs import _matches_content_addressed_file

    directory = tmp_path / ("a" * 64 + ".csv")
    directory.mkdir()

    assert _matches_content_addressed_file(directory, 0, "a" * 64) is False

def test_portable_bundle_import_rejects_symlink_without_following_it(tmp_path):
    from ashare.backtest.portable_inputs import import_external_inputs

    target = tmp_path / "actual.zip"
    target.write_bytes(b"not-a-zip")
    link = tmp_path / "bundle.zip"
    link.symlink_to(target)

    with pytest.raises(BacktestError, match="损坏或不可读取|安全打开|不得通过符号链接读取"):
        import_external_inputs(link, tmp_path / "artifacts")
    assert not (tmp_path / "artifacts" / "external_inputs").exists()



def test_apply_external_inputs_fails_closed_without_no_follow_support(tmp_path, monkeypatch):
    import os
    from dataclasses import dataclass
    from ashare.backtest.portable_inputs import apply_external_inputs_to_config

    raw = b"safe-input"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = tmp_path / f"{digest}.csv"
    artifact.write_bytes(raw)

    @dataclass
    class Config:
        factor_data_path: str | None = None

    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    with pytest.raises(BacktestError, match="不支持安全打开"):
        apply_external_inputs_to_config(
            Config(), {"factor_data_path": str(artifact)},
        )


def test_content_addressed_verification_fails_closed_without_no_follow_support(
    tmp_path, monkeypatch,
):
    import os
    from ashare.backtest.portable_inputs import _matches_content_addressed_file

    raw = b"immutable-input"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = tmp_path / f"{digest}.csv"
    artifact.write_bytes(raw)

    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)

    assert _matches_content_addressed_file(artifact, len(raw), digest) is False


def _write_portable_bundle(path, entries, compression=None):
    import json
    import zipfile

    if compression is None:
        compression = zipfile.ZIP_DEFLATED
    manifest_entries = []
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        for field_name, raw in entries.items():
            digest = hashlib.sha256(raw).hexdigest()
            member = f"inputs/{field_name}/{digest}.csv"
            archive.writestr(member, raw)
            manifest_entries.append({
                "field_name": field_name,
                "member": member,
                "sha256": digest,
                "size_bytes": len(raw),
            })
        archive.writestr("manifest.json", json.dumps({
            "schema_version": 1,
            "source_run_id": "portable-run-1",
            "inputs": manifest_entries,
        }, sort_keys=True, separators=(",", ":")))


def test_portable_bundle_import_installs_verified_inputs_idempotently(tmp_path):
    from ashare.backtest.portable_inputs import import_external_inputs

    raw = b"code,date,factor\\nsh600000,2026-12-21,1.25\\n"
    bundle = tmp_path / "inputs.zip"
    _write_portable_bundle(bundle, {"factor_data_path": raw})
    artifact_root = tmp_path / "artifacts"

    first = import_external_inputs(bundle, artifact_root)
    second = import_external_inputs(bundle, artifact_root)

    digest = hashlib.sha256(raw).hexdigest()
    expected = artifact_root / "external_inputs" / f"{digest}.csv"
    assert first == second == {"factor_data_path": str(expected)}
    assert expected.read_bytes() == raw


def test_portable_bundle_preflights_all_existing_objects_before_installing(
    tmp_path,
):
    from ashare.backtest.portable_inputs import import_external_inputs

    first_raw = b"first immutable input"
    second_raw = b"second immutable input"
    bundle = tmp_path / "inputs.zip"
    _write_portable_bundle(bundle, {
        "factor_data_path": first_raw,
        "security_status_path": second_raw,
    })

    artifact_dir = tmp_path / "artifacts" / "external_inputs"
    artifact_dir.mkdir(parents=True)
    second_digest = hashlib.sha256(second_raw).hexdigest()
    (artifact_dir / f"{second_digest}.csv").write_bytes(b"corrupt")

    with pytest.raises(BacktestError, match="损坏的同名内容寻址工件"):
        import_external_inputs(bundle, tmp_path / "artifacts")

    first_digest = hashlib.sha256(first_raw).hexdigest()
    assert not (artifact_dir / f"{first_digest}.csv").exists()


@pytest.mark.parametrize(
    "expected_size,digest",
    [
        (True, "a" * 64),
        (-1, "a" * 64),
        (MAX_INPUT_BYTES + 1, "a" * 64),
        (1.5, "a" * 64),
        (1, "not-a-digest"),
        (1, None),
    ],
)
def test_content_addressed_verification_rejects_invalid_expected_metadata_before_open(
    tmp_path, monkeypatch, expected_size, digest,
):
    import os
    from ashare.backtest.portable_inputs import _matches_content_addressed_file

    artifact = tmp_path / "artifact.csv"
    artifact.write_bytes(b"x")

    def unexpected_open(*_args, **_kwargs):
        raise AssertionError("invalid metadata must be rejected before opening the path")

    monkeypatch.setattr(os, "open", unexpected_open)
    assert _matches_content_addressed_file(
        artifact, expected_size, digest,
    ) is False


def test_portable_bundle_import_rejects_unsupported_compression_before_install(
    tmp_path,
):
    import zipfile
    from ashare.backtest.portable_inputs import import_external_inputs

    bundle = tmp_path / "bzip2-inputs.zip"
    _write_portable_bundle(
        bundle, {"factor_data_path": b"code,date,factor\\n"},
        compression=zipfile.ZIP_BZIP2,
    )

    with pytest.raises(BacktestError, match="不支持的压缩算法"):
        import_external_inputs(bundle, tmp_path / "artifacts")

    assert not (tmp_path / "artifacts" / "external_inputs").exists()


def test_portable_bundle_import_rejects_unknown_manifest_fields_before_install(tmp_path):
    import json
    import zipfile
    from ashare.backtest.portable_inputs import import_external_inputs

    raw = b"code,date,factor\nsh600000,2026-12-21,1.25\n"
    bundle = tmp_path / "unknown-manifest-field.zip"
    _write_portable_bundle(bundle, {"factor_data_path": raw})
    rewritten = tmp_path / "rewritten.zip"
    with zipfile.ZipFile(bundle, "r") as source, zipfile.ZipFile(rewritten, "w") as target:
        for item in source.infolist():
            payload = source.read(item.filename)
            if item.filename == "manifest.json":
                manifest = json.loads(payload.decode("utf-8"))
                manifest["unexpected"] = "ignored-by-old-reader"
                payload = json.dumps(manifest).encode("utf-8")
            target.writestr(item.filename, payload)

    artifact_root = tmp_path / "artifacts"
    with pytest.raises(BacktestError, match="清单字段集合无效"):
        import_external_inputs(rewritten, artifact_root)
    assert not (artifact_root / "external_inputs").exists()


def test_portable_bundle_import_normalizes_oversized_json_integer_before_install(tmp_path):
    import zipfile
    from ashare.backtest.portable_inputs import import_external_inputs

    bundle = tmp_path / "oversized-integer-manifest.zip"
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(
            "manifest.json",
            '{"schema_version":' + ("9" * 5000)
            + ',"source_run_id":"portable-run-1","inputs":[]}',
        )

    artifact_root = tmp_path / "artifacts"
    with pytest.raises(BacktestError, match="损坏或不可读取"):
        import_external_inputs(bundle, artifact_root)

    assert not (artifact_root / "external_inputs").exists()


@pytest.mark.parametrize(
    "payload",
    [
        '{"run_id":"run-1","run_id":"run-2"}',
        '{"run_id":"run-1","nested":{"x":1,"x":2}}',
        '{"run_id":"run-1","metric":NaN}',
        '{"run_id":"../escape"}',
        '{"run_id":"bad\\\\path"}',
        '[]',
    ],
)
def test_resume_checkpoint_rejects_ambiguous_or_unsafe_run_identity(tmp_path, payload):
    from ashare.backtest.service import _checkpoint_run_id

    checkpoint = tmp_path / "checkpoint.json"
    checkpoint.write_text(payload, encoding="utf-8")
    with pytest.raises(BacktestError):
        _checkpoint_run_id(checkpoint)


def test_resume_checkpoint_accepts_bounded_safe_run_identity(tmp_path):
    from ashare.backtest.service import _checkpoint_run_id

    checkpoint = tmp_path / "checkpoint.json"
    checkpoint.write_text('{"run_id":"run-2026_12.1"}', encoding="utf-8")
    assert _checkpoint_run_id(checkpoint) == "run-2026_12.1"
