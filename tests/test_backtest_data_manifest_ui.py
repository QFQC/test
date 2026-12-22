from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_backtest_detail_api_exposes_persisted_version_manifest():
    source = (ROOT / "ashare" / "web.py").read_text(encoding="utf-8")
    detail = source.split(
        '@app.get("/api/v1/backtests/runs/{run_id}"', 1
    )[1].split(
        '@app.get("/api/v1/backtests/runs/{run_id}/trade-preview"', 1
    )[0]
    assert '"versions": _json_safe(row.get("versions", {}))' in detail


def test_backtest_terminal_displays_version_manifest_in_run_detail():
    source = (ROOT / "ashare" / "v130_terminal.py").read_text(encoding="utf-8")
    assert "versions:data.versions" in source


def test_backtest_data_manifest_fingerprints_stock_metadata_without_copying_rows():
    source = (ROOT / "ashare" / "backtest" / "engine.py").read_text(encoding="utf-8")
    assert '"stock_metadata": _frame_fingerprint(' in source
