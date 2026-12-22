from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

import migrate
from ashare.database import (
    MYSQL_REQUIRED_MIGRATION_VERSIONS,
    assert_schema_migrated,
    create_database_engine,
)


REQUIRED_VERSIONS = (
    "0001_stock_master",
    "0002_market_data_base",
    "0003_collect_task_items",
    "0004_collect_task_lease",
    "0005_collect_log_lookup",
    "0006_daily_bar_market_fields",
    "0007_daily_valuation_fields",
    "0008_market_coverage_indexes",
    "0009_paper_trading",
    "0010_daily_price_limits",
    "0011_paper_execution_watermark",
    "0012_paper_order_expiry",
)


def _create_migrated_database(path: Path):
    engine = create_database_engine(path)
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE schema_migrations (
                version TEXT PRIMARY KEY,
                checksum TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            CREATE TABLE schema_migration_bootstrap (
                id INTEGER PRIMARY KEY,
                backup_path TEXT NOT NULL
            )
        """))
        for version in REQUIRED_VERSIONS:
            connection.execute(
                text("INSERT INTO schema_migrations(version, checksum) VALUES (:version, 'x')"),
                {"version": version},
            )
        connection.execute(
            text("INSERT INTO schema_migration_bootstrap(id, backup_path) VALUES (1, 'bootstrap.db')")
        )
    return engine


def test_mysql_schema_guard_requires_every_v120_v121_migration():
    assert MYSQL_REQUIRED_MIGRATION_VERSIONS == {
        "0013_v1_2_0_accounts_and_ml",
        "0014_v1_2_1_model_lifecycle",
        "0015_v1_2_1_rollout_account_binding",
        "0016_v1_2_1_rollout_nav_snapshots",
        "0017_v1_2_1_rollout_account_source",
        "0018_v1_2_1_candidate_scoped_rollout_accounts",
        "0019_v1_2_1_promotion_observation",
        "0020_v1_2_1_paired_incumbent_comparison",
        "0021_v1_2_1_paired_order_batch",
        "0022_v1_2_1_paired_market_input_fingerprint",
        "0023_v1_3_0_stock_money_flows",
        "0024_v1_3_0_price_alert_rules",
    }


def test_schema_guard_checks_current_migration_checksums(monkeypatch, tmp_path):
    database = tmp_path / "guard.db"
    engine = _create_migrated_database(database)
    monkeypatch.setattr(
        migrate,
        "migration_status",
        lambda path: [
            {"version": version, "status": "applied"}
            for version in REQUIRED_VERSIONS
        ],
    )

    try:
        result = assert_schema_migrated(engine)
        assert result["migration_count"] == len(REQUIRED_VERSIONS)
        assert result["bootstrap_backup_path"] == "bootstrap.db"
    finally:
        engine.dispose()


def test_schema_guard_rejects_missing_paper_execution_watermark(monkeypatch, tmp_path):
    database = tmp_path / "guard-missing-watermark.db"
    engine = _create_migrated_database(database)
    monkeypatch.setattr(
        migrate,
        "migration_status",
        lambda path: [
            {"version": version, "status": "applied"}
            for version in REQUIRED_VERSIONS
        ],
    )
    try:
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM schema_migrations WHERE version = '0011_paper_execution_watermark'")
            )
        with pytest.raises(
            RuntimeError,
            match="0011_paper_execution_watermark",
        ):
            assert_schema_migrated(engine)
    finally:
        engine.dispose()


def test_schema_guard_rejects_missing_paper_order_expiry(monkeypatch, tmp_path):
    database = tmp_path / "guard-missing-order-expiry.db"
    engine = _create_migrated_database(database)
    monkeypatch.setattr(
        migrate,
        "migration_status",
        lambda path: [
            {"version": version, "status": "applied"}
            for version in REQUIRED_VERSIONS
        ],
    )
    try:
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM schema_migrations WHERE version = '0012_paper_order_expiry'")
            )
        with pytest.raises(
            RuntimeError,
            match="0012_paper_order_expiry",
        ):
            assert_schema_migrated(engine)
    finally:
        engine.dispose()


def test_schema_guard_rejects_migration_checksum_drift(monkeypatch, tmp_path):
    database = tmp_path / "guard-drift.db"
    engine = _create_migrated_database(database)
    monkeypatch.setattr(
        migrate,
        "migration_status",
        lambda path: [
            {
                "version": version,
                "status": "checksum_mismatch" if version == "0003_collect_task_items" else "applied",
            }
            for version in REQUIRED_VERSIONS
        ],
    )

    try:
        with pytest.raises(RuntimeError, match="0003_collect_task_items=checksum_mismatch"):
            assert_schema_migrated(engine)
    finally:
        engine.dispose()



def test_schema_guard_does_not_create_missing_database_file(tmp_path):
    database = tmp_path / "missing.db"
    engine = create_database_engine(database)

    try:
        with pytest.raises(RuntimeError, match="Database file does not exist"):
            assert_schema_migrated(engine)
        assert not database.exists()
    finally:
        engine.dispose()



def test_schema_guard_rejects_missing_price_alert_migration(monkeypatch, tmp_path):
    database = tmp_path / "guard-missing-price-alerts.db"
    engine = _create_migrated_database(database)
    monkeypatch.setattr(
        migrate,
        "migration_status",
        lambda path: [
            {"version": version, "status": "applied"}
            for version in REQUIRED_VERSIONS
        ],
    )
    try:
        with engine.begin() as connection:
            connection.execute(
                text("INSERT INTO schema_migrations(version, checksum) VALUES ('0024_v1_3_0_price_alert_rules', 'x')")
            )
            connection.execute(
                text("DELETE FROM schema_migrations WHERE version = '0024_v1_3_0_price_alert_rules'")
            )
        with pytest.raises(RuntimeError, match="0024_v1_3_0_price_alert_rules"):
            assert_schema_migrated(engine)
    finally:
        engine.dispose()
