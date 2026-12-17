from __future__ import annotations

import ast
from pathlib import Path

from ashare.backtest.versioning import (
    build_parameter_manifest,
    build_strategy_code_manifest,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _multi_config(*, first_params=None, allocation_mode="fixed_weight"):
    return {
        "backtest": {"strategy_name": "placeholder", "strategy_params": {"base": 1}},
        "multi_strategy": {
            "allocation_mode": allocation_mode,
            "conflict_policy": "sell_wins",
            "strategies": [
                {"name": "short_ma_alignment", "weight": 1.0,
                 "params": first_params or {"fast": 5}, "stock_pool": None},
                {"name": "short_volume_price", "weight": 2.0,
                 "params": {"volume_ratio": 1.5}, "stock_pool": ["600000"]},
            ],
        },
    }


def test_multi_strategy_manifest_resolves_nested_strategy_names_and_real_risk_filter():
    manifest = build_strategy_code_manifest(_multi_config(), project_root=PROJECT_ROOT)

    assert manifest["status"] == "available"
    assert manifest["strategy_names"] == ["short_ma_alignment", "short_volume_price"]
    paths = {item["path"] for item in manifest["files"]}
    assert "ashare/strategies/short_ma_alignment.py" in paths
    assert "ashare/strategies/short_volume_price.py" in paths
    assert "ashare/strategies/risk_filter.py" in paths
    assert "ashare/analysis/risk_filter.py" not in paths


def test_multi_strategy_parameter_fingerprint_covers_each_strategy_and_allocation():
    baseline = build_parameter_manifest(_multi_config())
    changed_strategy = build_parameter_manifest(_multi_config(first_params={"fast": 8}))
    changed_allocation = build_parameter_manifest(_multi_config(allocation_mode="equal_weight"))

    assert baseline["version"] != changed_strategy["version"]
    assert baseline["version"] != changed_allocation["version"]
    assert baseline["parameters"]["multi_strategy"]["strategies"]["short_ma_alignment"] == {"fast": 5}


def test_unknown_strategy_source_is_reported_unavailable(tmp_path):
    (tmp_path / "ashare" / "strategies").mkdir(parents=True)
    manifest = build_strategy_code_manifest(
        {"strategy_name": "does_not_exist"}, project_root=tmp_path
    )
    assert manifest["status"] == "unavailable"
    assert manifest["version"] is None
    assert manifest["missing_strategy_files"] == ["ashare/strategies/does_not_exist.py"]


def test_engine_checkpoint_expected_dates_are_defined_before_use():
    source = (PROJECT_ROOT / "ashare" / "backtest" / "engine.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    target = next(node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and node.name == "run_backtest")
    loads = [node.lineno for node in ast.walk(target)
             if isinstance(node, ast.Name) and node.id == "expected_dates" and isinstance(node.ctx, ast.Load)]
    stores = [node.lineno for node in ast.walk(target)
              if isinstance(node, ast.Name) and node.id == "expected_dates" and isinstance(node.ctx, ast.Store)]
    assert stores and loads
    assert min(stores) < min(loads)
