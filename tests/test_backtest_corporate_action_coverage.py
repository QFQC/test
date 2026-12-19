import hashlib
import json
from datetime import date

import pytest

from ashare.backtest.market_events import _read_csv, validate_corporate_action_coverage
from ashare.backtest.models import BacktestError


def _write_manifest(csv_path, **overrides):
    manifest = {
        "schema_version": 1,
        "source": "licensed-corporate-actions-feed",
        "coverage_start": "2026-01-01",
        "coverage_end": "2026-12-31",
        "coverage_complete": True,
        "csv_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
        "covered_codes": ["sh600000", "sz000001"],
    }
    manifest.update(overrides)
    (csv_path.parent / (csv_path.name + ".manifest.json")).write_text(
        json.dumps(manifest), encoding="utf-8"
    )


def test_strict_coverage_manifest_accepts_full_declared_scope(tmp_path):
    csv_path = tmp_path / "corporate_actions.csv"
    csv_path.write_text("code,record_date\n", encoding="utf-8")
    _write_manifest(csv_path)

    result = validate_corporate_action_coverage(
        csv_path, ["sh600000", "sz000001"],
        date(2026, 2, 1), date(2026, 11, 30),
    )

    assert result["coverage_complete"] is True
    assert result["source"] == "licensed-corporate-actions-feed"


def test_strict_coverage_manifest_rejects_missing_requested_security(tmp_path):
    csv_path = tmp_path / "corporate_actions.csv"
    csv_path.write_text("code,record_date\n", encoding="utf-8")
    _write_manifest(csv_path, covered_codes=["sh600000"])

    with pytest.raises(BacktestError, match="未声明以下回测证券"):
        validate_corporate_action_coverage(
            csv_path, ["sh600000", "sz000001"],
            date(2026, 2, 1), date(2026, 11, 30),
        )


def test_strict_coverage_manifest_rejects_incomplete_or_short_date_range(tmp_path):
    csv_path = tmp_path / "corporate_actions.csv"
    csv_path.write_text("code,record_date\n", encoding="utf-8")
    _write_manifest(csv_path, coverage_complete=False)

    with pytest.raises(BacktestError, match="coverage_complete=true"):
        validate_corporate_action_coverage(
            csv_path, ["sh600000"],
            date(2026, 2, 1), date(2026, 11, 30),
        )

    _write_manifest(csv_path, coverage_start="2026-03-01")
    with pytest.raises(BacktestError, match="未覆盖回测区间"):
        validate_corporate_action_coverage(
            csv_path, ["sh600000"],
            date(2026, 2, 1), date(2026, 11, 30),
        )


def test_strict_coverage_manifest_is_mandatory(tmp_path):
    csv_path = tmp_path / "corporate_actions.csv"
    csv_path.write_text("code,record_date\n", encoding="utf-8")

    with pytest.raises(BacktestError, match="缺少覆盖清单"):
        validate_corporate_action_coverage(
            csv_path, ["sh600000"],
            date(2026, 2, 1), date(2026, 11, 30),
        )


def test_strict_coverage_manifest_rejects_changed_csv_bytes(tmp_path):
    csv_path = tmp_path / "corporate_actions.csv"
    csv_path.write_text("code,record_date\\nsh600000,2026-12-14\\n", encoding="utf-8")
    _write_manifest(csv_path)
    csv_path.write_text(
        "code,record_date\\nsh600000,2026-12-14\\nsh000001,2026-12-15\\n",
        encoding="utf-8",
    )

    with pytest.raises(BacktestError, match="csv_sha256"):
        validate_corporate_action_coverage(
            csv_path, ["sh600000"],
            date(2026, 2, 1), date(2026, 11, 30),
        )



def test_corporate_action_csv_read_rejects_bytes_changed_after_manifest_validation(tmp_path):
    csv_path = tmp_path / "corporate_actions.csv"
    csv_path.write_text("code,record_date\\nsh600000,2026-12-14\\n", encoding="utf-8")
    expected_sha256 = hashlib.sha256(csv_path.read_bytes()).hexdigest()

    # Simulate replacement between coverage-manifest validation and parsing.
    csv_path.write_text(
        "code,record_date\\nsh600000,2026-12-14\\nsz000001,2026-12-15\\n",
        encoding="utf-8",
    )

    with pytest.raises(BacktestError, match="覆盖校验后发生变化"):
        _read_csv(csv_path, "公司行为", expected_sha256=expected_sha256)


def test_corporate_action_csv_read_parses_the_attested_bytes(tmp_path):
    csv_path = tmp_path / "corporate_actions.csv"
    csv_path.write_text("code,record_date\\nsh600000,2026-12-14\\n", encoding="utf-8")
    expected_sha256 = hashlib.sha256(csv_path.read_bytes()).hexdigest()

    frame = _read_csv(csv_path, "公司行为", expected_sha256=expected_sha256)

    assert frame["code"].tolist() == ["sh600000"]
