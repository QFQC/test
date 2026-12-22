from pathlib import Path


def test_screener_history_ui_opens_saved_result_snapshot_without_rescanning():
    source = (Path(__file__).resolve().parents[1] / "ashare" / "v130_terminal.py").read_text(
        encoding="utf-8"
    )
    assert 'id="screenHistoryDetail"' in source
    assert "loadScreenHistoryDetail" in source
    assert 'data-screen-history-id' in source
    assert '"/api/v1/research/screener/history/"+encodeURIComponent(runId)' in source
    assert "item.results||[]" in source
    assert "历史结果快照" in source
