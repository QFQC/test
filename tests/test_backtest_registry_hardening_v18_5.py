from __future__ import annotations

import ast
from pathlib import Path


def _source():
    return (Path(__file__).resolve().parents[1] / "ashare/backtest/run_registry.py").read_text(encoding="utf-8")


def _function_source(name):
    tree = ast.parse(_source())
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(_source(), node)
    raise AssertionError(f"missing function: {name}")


def test_registry_uses_platform_file_lock_implementations():
    source = _source()
    assert "msvcrt.locking" in source
    assert "fcntl.flock" in source
    assert '_registry_locked("run", "run_id")' in source


def test_update_run_requires_running_state_for_status_transition():
    body = _function_source("update_run")
    assert 'if old_status != "running"' in body
    assert "必须先通过 start_resume" in body


def test_resume_only_accepts_running_or_failed_tasks():
    body = _function_source("start_resume")
    assert 'current_status not in {"running", "failed"}' in body


def test_optimization_registration_persists_intermediate_status():
    body = _function_source("register_optimization_result")
    assert '"registration_status": state' in body
    assert '"registration_status": "completed"' in body
    assert "persist_batch_progress()" in body



def test_result_summary_preserves_config_independent_data_fingerprint():
    body = _function_source("summarize_result")
    assert '"data_fingerprint": (result.metadata or {}).get("data_fingerprint")' in body
