from datetime import date
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from ashare.backtest.engine import _capture_external_csv_inputs
from ashare.backtest.historical_rules import load_historical_price_limits
from ashare.backtest.models import BacktestError


def test_external_csv_snapshot_is_reused_after_source_replacement(tmp_path: Path):
    source = tmp_path / "limits.csv"
    original = (
        "code,trade_date,upper_limit,lower_limit\n"
        "600000,2024-01-02,11.0,9.0\n"
    ).encode()
    source.write_bytes(original)
    config = SimpleNamespace(historical_price_limits_path=str(source))

    snapshots, manifest = _capture_external_csv_inputs(config)
    source.write_text(
        "code,trade_date,upper_limit,lower_limit\n"
        "600000,2024-01-02,12.0,8.0\n",
        encoding="utf-8",
    )

    frame = load_historical_price_limits(
        str(source), ["600000"], date(2024, 1, 2), date(2024, 1, 2),
        source_bytes=snapshots["historical_price_limits_path"],
    )

    assert frame.iloc[0]["upper_limit"] == 11.0
    assert frame.iloc[0]["lower_limit"] == 9.0
    assert manifest["historical_price_limits_path"] == {
        "sha256": sha256(original).hexdigest(),
        "size_bytes": len(original),
    }


def test_external_csv_snapshot_rejects_missing_configured_file(tmp_path: Path):
    config = SimpleNamespace(
        historical_price_limits_path=str(tmp_path / "missing.csv")
    )

    with pytest.raises(BacktestError, match="找不到回测输入文件"):
        _capture_external_csv_inputs(config)
