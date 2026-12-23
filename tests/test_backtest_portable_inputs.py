import hashlib
import json
import zipfile
import zlib
from datetime import date

import pytest

from ashare.backtest.models import BacktestConfig, BacktestError
from ashare.backtest.portable_inputs import (
    apply_external_inputs_to_config,
    export_external_inputs,
    import_external_inputs,
)
from ashare.backtest.run_registry import BacktestRunRegistry


def _registry_with_input(tmp_path, *, field_name="factor_data_path", raw=b"code,score\nsh600000,1.5\n"):
    root = tmp_path / "source-registry"
    registry = BacktestRunRegistry(root)
    run_id = "portable-run-001"
    registry.create_run(run_id=run_id, config={"strategy_name": "example"})
    digest = hashlib.sha256(raw).hexdigest()
    artifact_dir = root / "artifacts" / "external_inputs"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / f"{digest}.csv").write_bytes(raw)
    registry.update_run(
        run_id,
        status="completed",
        result={
            "data_manifest": {
                "external_csv_inputs": {
                    field_name: {
                        "artifact_ref": f"external_inputs/{digest}.csv",
                        "sha256": digest,
                        "size_bytes": len(raw),
                    }
                }
            }
        },
    )
    return registry, run_id, raw


def test_portable_external_input_bundle_round_trips_across_registry_roots(tmp_path):
    source, run_id, raw = _registry_with_input(tmp_path)
    bundle = tmp_path / "portable-inputs.zip"
    exported = export_external_inputs(source, run_id, bundle)

    imported = import_external_inputs(bundle, tmp_path / "target-registry" / "artifacts")
    path = imported["factor_data_path"]

    assert exported["input_count"] == 1
    assert hashlib.sha256(bundle.read_bytes()).hexdigest() == exported["bundle_sha256"]
    assert open(path, "rb").read() == raw

    config = BacktestConfig(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
    )
    replay_config = apply_external_inputs_to_config(config, imported)
    assert replay_config.factor_data_path == path
    assert config.factor_data_path is None


def test_portable_import_rejects_modified_payload(tmp_path):
    source, run_id, _ = _registry_with_input(tmp_path)
    bundle = tmp_path / "portable-inputs.zip"
    export_external_inputs(source, run_id, bundle)

    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(bundle, "r") as original:
        manifest = json.loads(original.read("manifest.json"))
        member = manifest["inputs"][0]["member"]
        entries = {name: original.read(name) for name in original.namelist()}
    entries[member] = b"tampered"
    with zipfile.ZipFile(tampered, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)

    with pytest.raises(BacktestError, match="校验失败"):
        import_external_inputs(tampered, tmp_path / "target")


def test_portable_import_rejects_undeclared_and_traversal_members(tmp_path):
    source, run_id, _ = _registry_with_input(tmp_path)
    bundle = tmp_path / "portable-inputs.zip"
    export_external_inputs(source, run_id, bundle)

    with zipfile.ZipFile(bundle, "r") as original:
        entries = {name: original.read(name) for name in original.namelist()}
    extra = tmp_path / "extra.zip"
    with zipfile.ZipFile(extra, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
        archive.writestr("../escape.csv", b"bad")
    with pytest.raises(BacktestError, match="非法路径"):
        import_external_inputs(extra, tmp_path / "target")

    traversal = tmp_path / "traversal.zip"
    manifest = json.loads(entries["manifest.json"])
    manifest["inputs"][0]["member"] = "../escape.csv"
    with zipfile.ZipFile(traversal, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for name, payload in entries.items():
            if name != "manifest.json":
                archive.writestr(name, payload)
    with pytest.raises(BacktestError, match="引用无效|非法路径"):
        import_external_inputs(traversal, tmp_path / "target-2")


def test_portable_export_rejects_unlisted_or_unsupported_inputs(tmp_path):
    source, run_id, raw = _registry_with_input(tmp_path)
    record = source.get_run(run_id)
    digest = hashlib.sha256(raw).hexdigest()
    record["result"]["data_manifest"]["external_csv_inputs"]["unexpected_path"] = {
        "artifact_ref": f"external_inputs/{digest}.csv",
        "sha256": digest,
        "size_bytes": len(raw),
    }
    from ashare.backtest.run_registry import _atomic_json
    _atomic_json(source._run_path(run_id), record)

    with pytest.raises(BacktestError, match="不支持字段"):
        export_external_inputs(source, run_id, tmp_path / "bad.zip")


def test_apply_external_inputs_rejects_missing_or_unknown_paths(tmp_path):
    config = BacktestConfig(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
    )
    with pytest.raises(BacktestError):
        apply_external_inputs_to_config(config, {"factor_data_path": str(tmp_path / "missing.csv")})
    with pytest.raises(BacktestError):
        apply_external_inputs_to_config(config, {"not_a_config_field": str(tmp_path / "x")})



def test_portable_import_rejects_malformed_manifest_types(tmp_path):
    source, run_id, _ = _registry_with_input(tmp_path)
    bundle = tmp_path / "portable-inputs.zip"
    export_external_inputs(source, run_id, bundle)
    with zipfile.ZipFile(bundle, "r") as original:
        entries = {name: original.read(name) for name in original.namelist()}

    mutations = [
        lambda manifest: manifest.update({"schema_version": True}),
        lambda manifest: manifest["inputs"][0].update({"field_name": []}),
        lambda manifest: manifest["inputs"][0].update({"member": []}),
    ]
    for index, mutate in enumerate(mutations):
        manifest = json.loads(entries["manifest.json"])
        mutate(manifest)
        malformed = tmp_path / f"malformed-{index}.zip"
        with zipfile.ZipFile(malformed, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            for name, payload in entries.items():
                if name != "manifest.json":
                    archive.writestr(name, payload)
        with pytest.raises(BacktestError):
            import_external_inputs(malformed, tmp_path / f"target-{index}")



def test_portable_import_rejects_duplicate_json_manifest_keys(tmp_path):
    source, run_id, _ = _registry_with_input(tmp_path)
    bundle = tmp_path / "portable-inputs.zip"
    export_external_inputs(source, run_id, bundle)
    with zipfile.ZipFile(bundle, "r") as original:
        entries = {name: original.read(name) for name in original.namelist()}
    raw_manifest = entries["manifest.json"].decode("utf-8")
    assert '"schema_version":1,' in raw_manifest
    entries["manifest.json"] = raw_manifest.replace(
        '"schema_version":1,',
        '"schema_version":1,"schema_version":1,',
        1,
    ).encode("utf-8")
    malformed = tmp_path / "duplicate-keys.zip"
    with zipfile.ZipFile(malformed, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    with pytest.raises(BacktestError, match="重复字段"):
        import_external_inputs(malformed, tmp_path / "target")

def test_portable_import_does_not_create_target_store_for_invalid_archive(tmp_path):
    invalid = tmp_path / "invalid.zip"
    with zipfile.ZipFile(invalid, "w") as archive:
        archive.writestr("../escape.csv", b"not allowed")

    target_root = tmp_path / "target-registry" / "artifacts"
    with pytest.raises(BacktestError, match="缺少清单|非法路径"):
        import_external_inputs(invalid, target_root)

    assert not target_root.exists()
    assert not (target_root / "external_inputs").exists()



def test_portable_import_rejects_excessive_zip_member_count(tmp_path):
    bundle = tmp_path / "too-many-members.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps({
            "schema_version": 1,
            "source_run_id": "portable-run-001",
            "inputs": [{
                "field_name": "factor_data_path",
                "member": "inputs/factor_data_path/" + "a" * 64 + ".csv",
                "sha256": "a" * 64,
                "size_bytes": 0,
            }],
        }))
        for index in range(11):
            archive.writestr(f"padding/{index}.bin", b"")
    with pytest.raises(BacktestError, match="成员数量"):
        import_external_inputs(bundle, tmp_path / "target")


def test_portable_import_rejects_oversized_manifest_before_json_parse(tmp_path):
    from ashare.backtest.portable_inputs import MAX_MANIFEST_BYTES

    bundle = tmp_path / "oversized-manifest.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", b" " * (MAX_MANIFEST_BYTES + 1))
    with pytest.raises(BacktestError, match="清单超过大小限制"):
        import_external_inputs(bundle, tmp_path / "target")
    assert not (tmp_path / "target").exists()



def test_portable_import_rejects_unsupported_compression_before_install(tmp_path):
    bundle = tmp_path / "unsupported-compression.zip"
    raw = b"code,score\\nsh600000,1.5\\n"
    digest = hashlib.sha256(raw).hexdigest()
    member = f"inputs/factor_data_path/{digest}.csv"
    manifest = {
        "schema_version": 1,
        "source_run_id": "portable-run-001",
        "inputs": [{
            "field_name": "factor_data_path",
            "member": member,
            "sha256": digest,
            "size_bytes": len(raw),
        }],
    }
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(member, raw, compress_type=zipfile.ZIP_BZIP2)

    target_root = tmp_path / "target-registry" / "artifacts"
    with pytest.raises(BacktestError, match="不支持的压缩算法"):
        import_external_inputs(bundle, target_root)
    assert not target_root.exists()


def test_portable_import_rejects_symlink_members_before_install(tmp_path):
    bundle = tmp_path / "symlink-member.zip"
    digest = hashlib.sha256(b"target").hexdigest()
    member = f"inputs/factor_data_path/{digest}.csv"
    manifest = {
        "schema_version": 1,
        "source_run_id": "portable-run-001",
        "inputs": [{
            "field_name": "factor_data_path",
            "member": member,
            "sha256": digest,
            "size_bytes": len(b"target"),
        }],
    }
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        info = zipfile.ZipInfo(member)
        info.create_system = 3
        info.external_attr = (0o120777 << 16)
        archive.writestr(info, b"target")

    target_root = tmp_path / "target" / "artifacts"
    with pytest.raises(BacktestError, match="符号链接"):
        import_external_inputs(bundle, target_root)

    assert not target_root.exists()


def test_portable_import_preflights_all_existing_targets_before_install(tmp_path):
    first_raw = b"new immutable input"
    second_raw = b"expected immutable input"
    first_digest = hashlib.sha256(first_raw).hexdigest()
    second_digest = hashlib.sha256(second_raw).hexdigest()
    manifest = {
        "schema_version": 1,
        "source_run_id": "portable-run-preflight",
        "inputs": [
            {
                "field_name": "factor_data_path",
                "member": f"inputs/factor_data_path/{first_digest}.csv",
                "sha256": first_digest,
                "size_bytes": len(first_raw),
            },
            {
                "field_name": "security_status_path",
                "member": f"inputs/security_status_path/{second_digest}.csv",
                "sha256": second_digest,
                "size_bytes": len(second_raw),
            },
        ],
    }
    bundle = tmp_path / "preflight.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(manifest["inputs"][0]["member"], first_raw)
        archive.writestr(manifest["inputs"][1]["member"], second_raw)

    target_root = tmp_path / "target" / "artifacts" / "external_inputs"
    target_root.mkdir(parents=True)
    corrupt_target = target_root / f"{second_digest}.csv"
    corrupt_target.write_bytes(b"tampered")

    with pytest.raises(BacktestError, match="损坏的同名"):
        import_external_inputs(bundle, target_root.parent)

    assert not (target_root / f"{first_digest}.csv").exists()
    assert corrupt_target.read_bytes() == b"tampered"


def test_portable_import_rolls_back_new_links_when_later_install_fails(tmp_path, monkeypatch):
    import ashare.backtest.portable_inputs as portable

    first_raw = b"first new immutable input"
    second_raw = b"second new immutable input"
    first_digest = hashlib.sha256(first_raw).hexdigest()
    second_digest = hashlib.sha256(second_raw).hexdigest()
    manifest = {
        "schema_version": 1,
        "source_run_id": "portable-run-rollback",
        "inputs": [
            {
                "field_name": "factor_data_path",
                "member": f"inputs/factor_data_path/{first_digest}.csv",
                "sha256": first_digest,
                "size_bytes": len(first_raw),
            },
            {
                "field_name": "security_status_path",
                "member": f"inputs/security_status_path/{second_digest}.csv",
                "sha256": second_digest,
                "size_bytes": len(second_raw),
            },
        ],
    }
    bundle = tmp_path / "rollback.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(manifest["inputs"][0]["member"], first_raw)
        archive.writestr(manifest["inputs"][1]["member"], second_raw)

    target_root = tmp_path / "target" / "artifacts"
    real_link = portable.os.link
    calls = 0

    def fail_second_link(source, destination):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated storage failure")
        return real_link(source, destination)

    monkeypatch.setattr(portable.os, "link", fail_second_link)
    with pytest.raises(OSError, match="simulated storage failure"):
        import_external_inputs(bundle, target_root)

    installed_dir = target_root / "external_inputs"
    assert not (installed_dir / f"{first_digest}.csv").exists()
    assert not (installed_dir / f"{second_digest}.csv").exists()
    assert list(installed_dir.iterdir()) == []


def test_apply_external_inputs_rejects_content_changed_after_import(tmp_path):
    config = BacktestConfig(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
    )
    original = b"verified factor input"
    digest = hashlib.sha256(original).hexdigest()
    artifact = tmp_path / f"{digest}.csv"
    artifact.write_bytes(b"tampered after import")

    with pytest.raises(BacktestError, match="摘要校验失败"):
        apply_external_inputs_to_config(config, {"factor_data_path": str(artifact)})


def test_apply_external_inputs_rejects_symlink_artifact(tmp_path):
    config = BacktestConfig(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
    )
    raw = b"verified factor input"
    digest = hashlib.sha256(raw).hexdigest()
    source = tmp_path / "source.csv"
    source.write_bytes(raw)
    link = tmp_path / f"{digest}.csv"
    link.symlink_to(source)

    with pytest.raises(BacktestError, match="普通文件"):
        apply_external_inputs_to_config(config, {"factor_data_path": str(link)})


def test_portable_import_normalizes_decompression_errors(tmp_path, monkeypatch):
    source, run_id, _ = _registry_with_input(tmp_path)
    bundle = tmp_path / "portable-inputs.zip"
    export_external_inputs(source, run_id, bundle)

    real_read = zipfile.ZipFile.read

    def fail_payload_read(archive, name, *args, **kwargs):
        if name != "manifest.json":
            raise zlib.error("invalid compressed data")
        return real_read(archive, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "read", fail_payload_read)
    with pytest.raises(BacktestError, match="归档损坏或不可读取"):
        import_external_inputs(bundle, tmp_path / "target")


def test_portable_export_rejects_symlink_destination_without_touching_target(tmp_path):
    source, run_id, _ = _registry_with_input(tmp_path)
    protected = tmp_path / "protected.zip"
    protected.write_bytes(b"keep existing content")
    destination = tmp_path / "export.zip"
    destination.symlink_to(protected)

    with pytest.raises(BacktestError, match="符号链接"):
        export_external_inputs(source, run_id, destination)

    assert protected.read_bytes() == b"keep existing content"
    assert destination.is_symlink()


def test_portable_export_rejects_directory_destination(tmp_path):
    source, run_id, _ = _registry_with_input(tmp_path)
    destination = tmp_path / "export-directory"
    destination.mkdir()

    with pytest.raises(BacktestError, match="普通文件"):
        export_external_inputs(source, run_id, destination)

    assert destination.is_dir()


def test_portable_import_rejects_symlink_bundle_path(tmp_path):
    source, run_id, _ = _registry_with_input(tmp_path)
    bundle = tmp_path / "portable-inputs.zip"
    export_external_inputs(source, run_id, bundle)
    alias = tmp_path / "portable-inputs-alias.zip"
    alias.symlink_to(bundle)

    with pytest.raises(BacktestError, match="符号链接"):
        import_external_inputs(alias, tmp_path / "target" / "artifacts")

    assert not (tmp_path / "target").exists()


def test_portable_export_rejects_excessive_input_count_before_reading_artifacts(tmp_path, monkeypatch):
    source, run_id, raw = _registry_with_input(tmp_path)
    record = source.get_run(run_id)
    digest = hashlib.sha256(raw).hexdigest()
    external = record["result"]["data_manifest"]["external_csv_inputs"]
    for index in range(9):
        external[f"extra_{index}"] = {
            "artifact_ref": f"external_inputs/{digest}.csv",
            "sha256": digest,
            "size_bytes": len(raw),
        }
    from ashare.backtest.run_registry import _atomic_json
    _atomic_json(source._run_path(run_id), record)

    def unexpected_read(*args, **kwargs):
        raise AssertionError("artifact reads must not start for an oversized manifest")

    monkeypatch.setattr(source, "read_external_input_artifact", unexpected_read)
    with pytest.raises(BacktestError, match="输入数量无效"):
        export_external_inputs(source, run_id, tmp_path / "too-many-inputs.zip")
    assert not (tmp_path / "too-many-inputs.zip").exists()


def test_apply_external_inputs_rejects_non_csv_content_addressed_file(tmp_path):
    config = BacktestConfig(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
    )
    raw = b"verified factor input"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = tmp_path / f"{digest}.txt"
    artifact.write_bytes(raw)

    with pytest.raises(BacktestError, match="内容摘要"):
        apply_external_inputs_to_config(config, {"factor_data_path": str(artifact)})


def test_apply_external_inputs_rejects_oversized_artifact_before_reading(tmp_path, monkeypatch):
    from pathlib import Path

    config = BacktestConfig(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
    )
    raw = b"small placeholder"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = tmp_path / f"{digest}.csv"
    with artifact.open("wb") as stream:
        stream.truncate(64 * 1024 * 1024 + 1)

    def unexpected_read(_path):
        raise AssertionError("oversized artifact must be rejected before reading")

    monkeypatch.setattr(Path, "read_bytes", unexpected_read)
    with pytest.raises(BacktestError, match="单文件大小限制"):
        apply_external_inputs_to_config(config, {"factor_data_path": str(artifact)})


def test_portable_artifact_collision_checks_size_before_reading(tmp_path, monkeypatch):
    from pathlib import Path
    from ashare.backtest.portable_inputs import _matches_content_addressed_file

    artifact = tmp_path / ("a" * 64 + ".csv")
    artifact.write_bytes(b"x" * 1024)

    def unexpected_read(_path):
        raise AssertionError("size mismatch must be rejected before reading")

    monkeypatch.setattr(Path, "read_bytes", unexpected_read)
    assert _matches_content_addressed_file(artifact, 1, "a" * 64) is False


def test_apply_external_inputs_opens_artifact_without_following_symlinks(tmp_path, monkeypatch):
    import os
    import ashare.backtest.portable_inputs as portable

    config = BacktestConfig(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
    )
    raw = b"verified factor input"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = tmp_path / f"{digest}.csv"
    artifact.write_bytes(raw)
    real_open = portable.os.open
    observed = {}

    def guarded_open(path, flags, *args, **kwargs):
        observed["flags"] = flags
        if hasattr(os, "O_NOFOLLOW"):
            assert flags & os.O_NOFOLLOW
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(portable.os, "open", guarded_open)
    applied = apply_external_inputs_to_config(
        config, {"factor_data_path": str(artifact)}
    )

    assert applied.factor_data_path == str(artifact)
    assert "flags" in observed

def test_service_can_export_import_and_prepare_portable_backtest_config(tmp_path):
    from ashare.backtest.service import (
        export_backtest_external_inputs,
        import_backtest_external_inputs,
        prepare_backtest_config_from_portable_inputs,
    )

    source, run_id, raw = _registry_with_input(tmp_path)
    bundle = tmp_path / "service-portable-inputs.zip"
    exported = export_backtest_external_inputs(
        run_id, bundle, task_store_dir=source.root,
    )
    assert exported["source_run_id"] == run_id
    assert exported["input_count"] == 1

    artifact_root = tmp_path / "replay-artifacts"
    imported = import_backtest_external_inputs(bundle, artifact_root)
    assert imported["factor_data_path"].endswith(".csv")
    assert open(imported["factor_data_path"], "rb").read() == raw

    config = BacktestConfig(
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        strategy_name="short_momentum_breakout",
    )
    replay_config = prepare_backtest_config_from_portable_inputs(
        config, bundle, artifact_root,
    )
    assert replay_config.factor_data_path == imported["factor_data_path"]
    assert config.factor_data_path is None


def test_service_export_requires_configured_registry(tmp_path):
    from ashare.backtest.service import export_backtest_external_inputs

    with pytest.raises(BacktestError, match="未配置回测任务注册目录"):
        export_backtest_external_inputs("portable-run-001", tmp_path / "bundle.zip")



def test_import_rejects_excessively_nested_manifest_without_creating_store(tmp_path):
    bundle = tmp_path / "deep-manifest.zip"
    target_root = tmp_path / "target"
    deeply_nested = ("[" * 1500) + "0" + ("]" * 1500)
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", deeply_nested)

    with pytest.raises(BacktestError, match="清单字段集合无效"):
        import_external_inputs(bundle, target_root)

    assert not (target_root / "external_inputs").exists()


def test_import_rejects_special_file_members_before_creating_store(tmp_path):
    import stat

    bundle = tmp_path / "special-member.zip"
    target_root = tmp_path / "target"
    raw = b"not a regular file"
    digest = hashlib.sha256(raw).hexdigest()
    manifest = {
        "schema_version": 1,
        "source_run_id": "portable-run-special",
        "inputs": [{
            "field_name": "factor_data_path",
            "member": f"inputs/factor_data_path/{digest}.csv",
            "sha256": digest,
            "size_bytes": len(raw),
        }],
    }
    info = zipfile.ZipInfo(f"inputs/factor_data_path/{digest}.csv")
    info.create_system = 3
    info.external_attr = (stat.S_IFIFO | 0o600) << 16
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        archive.writestr(info, raw)

    with pytest.raises(BacktestError, match="特殊文件类型"):
        import_external_inputs(bundle, target_root)

    assert not (target_root / "external_inputs").exists()
