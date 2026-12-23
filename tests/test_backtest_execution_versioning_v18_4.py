from __future__ import annotations

from pathlib import Path

from ashare.backtest.versioning import (
    build_engine_code_manifest,
    build_version_manifest,
)


ENGINE_FILES = (
    "engine.py", "broker.py", "portfolio.py", "risk.py", "risk_manager.py",
    "commission.py", "limit_rules.py", "historical_rules.py", "market_events.py",
    "security_reorganizations.py", "data_loader.py", "multi_strategy.py",
    "portfolio_analytics.py", "benchmark.py", "performance.py",
    "checkpoint.py", "models.py",
)


def _project_with_engine_files(root: Path) -> None:
    target = root / "ashare" / "backtest"
    target.mkdir(parents=True)
    for name in ENGINE_FILES:
        (target / name).write_text("initial:" + name, encoding="utf-8")


def test_engine_manifest_is_deterministic_and_covers_all_execution_modules(tmp_path):
    _project_with_engine_files(tmp_path)

    first = build_engine_code_manifest(project_root=tmp_path)
    second = build_engine_code_manifest(project_root=tmp_path)

    assert first["status"] == "available"
    assert first["version"] == second["version"]
    assert {item["path"] for item in first["files"]} == {
        "ashare/backtest/" + name for name in ENGINE_FILES
    }


def test_engine_manifest_changes_when_execution_logic_changes(tmp_path):
    _project_with_engine_files(tmp_path)
    before = build_engine_code_manifest(project_root=tmp_path)

    target = tmp_path / "ashare" / "backtest" / "broker.py"
    target.write_text("changed fill logic", encoding="utf-8")
    after = build_engine_code_manifest(project_root=tmp_path)

    assert before["version"] != after["version"]


def test_engine_manifest_fails_closed_when_required_module_is_missing(tmp_path):
    _project_with_engine_files(tmp_path)
    (tmp_path / "ashare" / "backtest" / "risk_manager.py").unlink()

    manifest = build_engine_code_manifest(project_root=tmp_path)

    assert manifest["status"] == "unavailable"
    assert manifest["version"] is None
    assert manifest["missing_files"] == ["ashare/backtest/risk_manager.py"]


def test_version_manifest_exposes_separate_execution_code_version():
    root = Path(__file__).resolve().parents[1]
    manifest = build_version_manifest(
        {"strategy_name": "short_ma_alignment"},
        project_root=root,
    )

    assert manifest["schema_version"] == 4
    assert manifest["execution_code"]["status"] == "available"
    assert len(manifest["execution_code"]["version"]) == 64
