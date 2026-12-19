from pathlib import Path

import pytest

from ashare.backtest.models import BacktestError
from ashare.backtest.run_registry import BacktestRunRegistry


def test_api_resume_claim_is_single_winner(tmp_path: Path):
    registry = BacktestRunRegistry(tmp_path)
    registry.create_run(run_id="resume-race", config={"strategy_name": "demo"})
    registry.update_run("resume-race", status="failed", error="interrupted")

    claimed = registry.start_resume(
        "resume-race", expected_status="failed"
    )
    assert claimed["status"] == "running"

    with pytest.raises(BacktestError, match="拒绝重复接管"):
        registry.start_resume(
            "resume-race", expected_status="failed"
        )

    assert registry.get_run("resume-race")["status"] == "running"
