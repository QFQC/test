from datetime import date
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from ashare.backtest.engine import _capture_external_csv_inputs
from ashare.backtest.historical_rules import load_historical_price_limits
from ashare.backtest.security_reorganizations import load_security_reorganizations
from ashare.backtest.commission import load_historical_fee_schedules
from ashare.backtest.market_events import load_security_status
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


@pytest.mark.parametrize(
    "loader, expected_error",
    [
        ("historical_rules", "读取逐日历史涨跌停价 CSV 失败"),
        ("security_reorganizations", "读取证券变更 CSV 失败"),
        ("commission", "读取历史费率 CSV 失败"),
        ("market_events", "读取历史证券状态文件失败"),
    ],
)
def test_captured_external_csv_bytes_do_not_require_source_path(
    tmp_path: Path, loader: str, expected_error: str
):
    missing_path = tmp_path / f"{loader}.csv"
    # Empty bytes intentionally fail CSV parsing after the source-path guard;
    # the failure must be a parse error, never a missing-file error.
    with pytest.raises(BacktestError, match=expected_error):
        if loader == "historical_rules":
            load_historical_price_limits(
                str(missing_path), ["600000"], date(2024, 1, 2), date(2024, 1, 2),
                source_bytes=b"",
            )
        elif loader == "security_reorganizations":
            load_security_reorganizations(
                str(missing_path), ["600000"], date(2024, 1, 2), date(2024, 1, 2),
                source_bytes=b"",
            )
        elif loader == "commission":
            load_historical_fee_schedules(
                str(missing_path), date(2024, 1, 2), date(2024, 1, 2),
                source_bytes=b"",
            )
        else:
            load_security_status(
                str(missing_path), ["600000"], date(2024, 1, 2), date(2024, 1, 2),
                source_bytes=b"",
            )
