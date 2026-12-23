from datetime import date
from types import SimpleNamespace

from ashare.backtest.checkpoint import fingerprint_payload
from ashare.backtest.run_registry import BacktestRunRegistry, summarize_result


def _result(manifest):
    return SimpleNamespace(
        strategy_name="test",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        initial_cash=100000.0,
        final_equity=101000.0,
        total_return=0.01,
        annualized_return=0.12,
        max_drawdown=0.02,
        sharpe_ratio=1.2,
        win_rate=0.55,
        profit_loss_ratio=1.1,
        trades=[],
        orders=[],
        warnings=[],
        metadata={
            "input_fingerprint": "a" * 64,
            "data_fingerprint": "b" * 64,
            "data_manifest": manifest,
            "run_id": "run-1",
        },
    )


def test_result_summary_retains_component_data_manifest():
    manifest = {
        "daily_bars": {"rows": 100, "sha256": "c" * 64},
        "financial_snapshots": {"rows": 20, "sha256": "d" * 64},
    }
    summary = summarize_result(_result(manifest))
    assert summary["data_manifest"] == manifest


def test_registry_persists_data_manifest_and_manifest_hash(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    config = {
        "strategy_name": "test",
        "strategy_params": {},
        "start_date": "2026-01-01",
        "end_date": "2026-01-31",
    }
    registry.create_run(run_id="run-1", config=config)
    manifest = {
        "daily_bars": {"rows": 100, "sha256": "c" * 64},
        "financial_snapshots": {"rows": 20, "sha256": "d" * 64},
    }
    registry.update_run(
        "run-1",
        status="completed",
        result={
            "input_fingerprint": "a" * 64,
            "data_fingerprint": fingerprint_payload(manifest),
            "data_manifest": manifest,
            "trade_count": 12,
        },
    )
    record = registry.get_run("run-1")
    assert record["versions"]["data"]["status"] == "available"
    assert record["versions"]["data"]["manifest"] == manifest
    assert len(record["versions"]["data"]["manifest_sha256"]) == 64


def test_registry_marks_missing_component_manifest_unavailable(tmp_path):
    registry = BacktestRunRegistry(tmp_path)
    config = {"strategy_name": "test", "strategy_params": {}}
    registry.create_run(run_id="run-2", config=config)
    registry.update_run(
        "run-2",
        status="completed",
        result={"input_fingerprint": "a" * 64},
    )
    data_version = registry.get_run("run-2")["versions"]["data"]
    assert data_version["status"] == "available"
    assert data_version["manifest_status"] == "unavailable"
    assert "逐项输入数据清单" in data_version["manifest_warning"]


def test_registry_rejects_mismatched_data_manifest_fingerprint(tmp_path):
    from ashare.backtest.models import BacktestError
    import pytest

    registry = BacktestRunRegistry(tmp_path)
    registry.create_run(run_id="run-3", config={"strategy_name": "test"})
    manifest = {"daily_bars": {"rows": 1, "sha256": "c" * 64}}
    with pytest.raises(BacktestError, match="数据清单与数据指纹不一致"):
        registry.update_run(
            "run-3",
            status="completed",
            result={
                "input_fingerprint": "a" * 64,
                "data_fingerprint": "f" * 64,
                "data_manifest": manifest,
            },
        )
    assert registry.get_run("run-3")["status"] == "running"


def test_registry_rejects_tampered_persisted_data_manifest(tmp_path):
    import json
    import pytest
    from ashare.backtest.models import BacktestError

    registry = BacktestRunRegistry(tmp_path)
    registry.create_run(run_id="run-4", config={"strategy_name": "test"})
    manifest = {"daily_bars": {"rows": 10, "sha256": "c" * 64}}
    registry.update_run(
        "run-4",
        status="completed",
        result={
            "input_fingerprint": "a" * 64,
            "data_fingerprint": fingerprint_payload(manifest),
            "data_manifest": manifest,
        },
    )

    path = registry._run_path("run-4")
    record = json.loads(path.read_text(encoding="utf-8"))
    record["versions"]["data"]["manifest"]["daily_bars"]["rows"] = 11
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(BacktestError, match="SHA-256 校验失败"):
        registry.get_run("run-4")


def test_registry_rejects_manifest_result_fingerprint_mismatch_on_read(tmp_path):
    import json
    import pytest
    from ashare.backtest.models import BacktestError

    registry = BacktestRunRegistry(tmp_path)
    registry.create_run(run_id="run-5", config={"strategy_name": "test"})
    manifest = {"daily_bars": {"rows": 10, "sha256": "c" * 64}}
    registry.update_run(
        "run-5",
        status="completed",
        result={
            "input_fingerprint": "a" * 64,
            "data_fingerprint": fingerprint_payload(manifest),
            "data_manifest": manifest,
        },
    )

    path = registry._run_path("run-5")
    record = json.loads(path.read_text(encoding="utf-8"))
    record["result"]["data_fingerprint"] = "f" * 64
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(BacktestError, match="与结果数据指纹不一致"):
        registry.get_run("run-5")


def test_registry_reads_external_input_artifact_only_after_digest_verification(tmp_path):
    import hashlib
    import pytest
    from ashare.backtest.models import BacktestError

    registry = BacktestRunRegistry(tmp_path)
    registry.create_run(run_id="artifact-run", config={"strategy_name": "test"})
    raw = b"code,date,factor\\nsh600000,2026-01-01,1.25\\n"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = tmp_path / "artifacts" / "external_inputs" / f"{digest}.csv"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(raw)
    manifest = {
        "external_csv_inputs": {
            "factor_data_path": {
                "sha256": digest, "size_bytes": len(raw),
                "artifact_ref": f"external_inputs/{digest}.csv",
            }
        }
    }
    registry.update_run("artifact-run", status="completed", result={
        "data_manifest": manifest,
        "data_fingerprint": fingerprint_payload(manifest),
    })
    actual, metadata = registry.read_external_input_artifact(
        "artifact-run", "factor_data_path",
    )
    assert actual == raw
    assert metadata["sha256"] == digest

    artifact.write_bytes(b"x" * len(raw))
    with pytest.raises(BacktestError, match="SHA-256 校验失败"):
        registry.read_external_input_artifact("artifact-run", "factor_data_path")


def test_registry_rejects_external_input_artifact_path_traversal(tmp_path):
    import pytest
    from ashare.backtest.models import BacktestError

    registry = BacktestRunRegistry(tmp_path)
    registry.create_run(run_id="artifact-run-2", config={"strategy_name": "test"})
    manifest = {
        "external_csv_inputs": {
            "factor_data_path": {
                "sha256": "a" * 64, "size_bytes": 1,
                "artifact_ref": "../../outside.csv",
            }
        }
    }
    registry.update_run("artifact-run-2", status="completed", result={
        "data_manifest": manifest,
        "data_fingerprint": fingerprint_payload(manifest),
    })
    with pytest.raises(BacktestError, match="引用无效"):
        registry.read_external_input_artifact("artifact-run-2", "factor_data_path")


def test_registry_rejects_non_regular_external_input_artifact(tmp_path):
    import hashlib
    import pytest
    from ashare.backtest.models import BacktestError

    registry = BacktestRunRegistry(tmp_path)
    registry.create_run(run_id="artifact-non-file", config={"strategy_name": "test"})
    raw = b"code,date,factor\\nsh600000,2026-01-01,1.25\\n"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = tmp_path / "artifacts" / "external_inputs" / f"{digest}.csv"
    artifact.mkdir(parents=True)
    manifest = {
        "external_csv_inputs": {
            "factor_data_path": {
                "sha256": digest, "size_bytes": len(raw),
                "artifact_ref": f"external_inputs/{digest}.csv",
            }
        }
    }
    registry.update_run("artifact-non-file", status="completed", result={
        "data_manifest": manifest,
        "data_fingerprint": fingerprint_payload(manifest),
    })

    with pytest.raises(BacktestError, match="类型或大小"):
        registry.read_external_input_artifact(
            "artifact-non-file", "factor_data_path",
        )
