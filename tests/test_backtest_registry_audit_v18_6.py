from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _source(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _method_source(name: str) -> str:
    source = _source("ashare/backtest/run_registry.py")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(source, node)
    raise AssertionError(f"missing method: {name}")


def test_registry_audit_is_read_only_and_reports_summary():
    body = _method_source("audit_registry")
    assert '"ok": errors == 0' in body
    assert '"errors": errors' in body
    assert '"warnings": warnings' in body
    assert "_atomic_json(" not in body


def test_registry_audit_checks_run_and_experiment_links():
    body = _method_source("audit_registry")
    for code in (
        "missing_experiment", "missing_experiment_backlink",
        "dangling_experiment_run", "experiment_backlink_mismatch",
    ):
        assert f'"{code}"' in body


def test_registry_audit_checks_optimization_batch_integrity():
    body = _method_source("audit_registry")
    for code in (
        "incomplete_batch_registration", "missing_trial_run",
        "trial_batch_link_mismatch", "duplicate_batch_trial_run",
    ):
        assert f'"{code}"' in body


def test_registry_audit_reports_corrupt_json_without_aborting_scan():
    body = _method_source("audit_registry")
    assert '"invalid_json"' in body
    assert "continue" in body


def test_registry_cli_exposes_read_only_audit_command():
    source = _source("ashare/backtest/registry_cli.py")
    assert 'sub.add_parser("audit"' in source
    assert 'registry.audit_registry(strict=args.strict)' in source
