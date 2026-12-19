from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import ashare.web as web


API_KEY = "x" * 40


@pytest.mark.parametrize("status", ["running", "failed"])
def test_incomplete_backtest_artifacts_are_not_listed_or_downloadable(
    monkeypatch, tmp_path: Path, status: str
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    report_dir = tmp_path / "reports" / "run-123"
    report_dir.mkdir(parents=True)
    (report_dir / "summary.json").write_text('{"partial": true}', encoding="utf-8")

    class FakeRegistry:
        def __new__(cls, *args, **kwargs):
            return super().__new__(cls)

        def get_run(self, run_id):
            assert run_id == "run-123"
            return {
                "run_id": run_id,
                "status": status,
                "config": {},
                "result": {},
                "checkpoint_path": None,
                "output_dir": str(report_dir),
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
    )
    client = TestClient(web.app)
    headers = {"X-API-Key": API_KEY}

    detail = client.get("/api/v1/backtests/runs/run-123", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["artifacts"] == []

    download = client.get(
        "/api/v1/backtests/runs/run-123/artifacts/summary.json",
        headers=headers,
    )
    assert download.status_code == 404


def test_completed_backtest_artifacts_remain_downloadable(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()
    report_dir = tmp_path / "reports" / "run-123"
    report_dir.mkdir(parents=True)
    (report_dir / "summary.json").write_text('{"complete": true}', encoding="utf-8")

    class FakeRegistry:
        def __new__(cls, *args, **kwargs):
            return super().__new__(cls)

        def get_run(self, run_id):
            return {
                "run_id": run_id,
                "status": "completed",
                "output_dir": str(report_dir),
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
    )
    response = TestClient(web.app).get(
        "/api/v1/backtests/runs/run-123/artifacts/summary.json",
        headers={"X-API-Key": API_KEY},
    )
    assert response.status_code == 200
    assert response.json() == {"complete": True}
