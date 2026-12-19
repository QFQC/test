from datetime import date

import pandas as pd
import pytest

from ashare.backtest.models import BacktestError
from ashare.backtest.portfolio_analytics import industry_on_day, load_industry_map


def test_industry_mapping_uses_effective_dated_membership(tmp_path):
    path = tmp_path / "industry.csv"
    pd.DataFrame([
        {
            "code": "sh600000", "industry": "银行",
            "effective_from": "2020-01-01", "effective_to": "2025-06-30",
        },
        {
            "code": "sh600000", "industry": "综合金融",
            "effective_from": "2025-07-01", "effective_to": "2030-12-31",
        },
    ]).to_csv(path, index=False)

    frame = load_industry_map(
        path, ["sh600000"], date(2024, 1, 1), date(2026, 12, 31)
    )

    assert industry_on_day(frame, "sh600000", date(2025, 6, 30)) == "银行"
    assert industry_on_day(frame, "sh600000", date(2025, 7, 1)) == "综合金融"
    assert industry_on_day(frame, "sh600000", date(2031, 1, 1)) == "未分类"


def test_industry_mapping_rejects_overlapping_effective_periods(tmp_path):
    path = tmp_path / "industry.csv"
    pd.DataFrame([
        {
            "code": "sh600000", "industry": "银行",
            "effective_from": "2020-01-01", "effective_to": "2025-07-01",
        },
        {
            "code": "sh600000", "industry": "综合金融",
            "effective_from": "2025-07-01", "effective_to": "2030-12-31",
        },
    ]).to_csv(path, index=False)

    with pytest.raises(BacktestError, match="有效期重叠"):
        load_industry_map(
            path, ["sh600000"], date(2024, 1, 1), date(2026, 12, 31)
        )


def test_industry_mapping_requires_both_effective_date_columns(tmp_path):
    path = tmp_path / "industry.csv"
    pd.DataFrame([{
        "code": "sh600000", "industry": "银行",
        "effective_from": "2020-01-01",
    }]).to_csv(path, index=False)

    with pytest.raises(BacktestError, match="必须同时提供"):
        load_industry_map(
            path, ["sh600000"], date(2024, 1, 1), date(2026, 12, 31)
        )


def test_static_industry_mapping_is_explicitly_marked(tmp_path):
    path = tmp_path / "industry.csv"
    pd.DataFrame([{
        "code": "sh600000", "industry": "银行",
    }]).to_csv(path, index=False)

    frame = load_industry_map(
        path, ["sh600000"], date(2024, 1, 1), date(2026, 12, 31)
    )

    assert frame.attrs.get("static_mapping") is True
    assert industry_on_day(frame, "sh600000", date(2025, 1, 1)) == "银行"


def test_industry_snapshot_remains_usable_after_source_file_is_removed(tmp_path):
    path = tmp_path / "industry.csv"
    snapshot = (
        b"code,industry,effective_from,effective_to\n"
        b"sh600000,bank,2020-01-01,2030-12-31\n"
    )
    path.write_bytes(snapshot)
    captured = path.read_bytes()
    path.unlink()

    frame = load_industry_map(
        path, ["sh600000"], date(2024, 1, 1), date(2026, 12, 31),
        source_bytes=captured,
    )

    assert industry_on_day(frame, "sh600000", date(2025, 1, 1)) == "bank"
