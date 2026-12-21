"""MySQL integration coverage for paired comparison account provisioning."""
from __future__ import annotations

import os
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ashare.ml import model_lifecycle_comparison
from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint


@pytest.mark.skipif(
    not os.getenv("STOCK1_TEST_MYSQL_URL"),
    reason="STOCK1_TEST_MYSQL_URL is not configured",
)
def test_paired_comparison_provisioning_is_atomic_scoped_and_idempotent(monkeypatch):
    engine = create_engine(
        os.environ["STOCK1_TEST_MYSQL_URL"],
        isolation_level="REPEATABLE READ",
        pool_pre_ping=True,
        pool_size=4,
        max_overflow=0,
    )
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("paired comparison provisioning requires MySQL 8")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(model_lifecycle_comparison, "SessionLocal", factory)

    owner_id = str(uuid.uuid4())
    pool_id = uuid.uuid4().hex[:16]
    horizon = 5
    candidate_id = None
    incumbent_id = None
    artifact_path = "/tmp/paired-comparison-test-model.json"
    fingerprint = stock_pool_pipeline_fingerprint(
        horizon=horizon, minimum_samples=1000,
        data_source="baostock", adjust_type="qfq",
    )
    model = {
        "owner_id": owner_id,
        "stock_pool_id": pool_id,
        "horizon": horizon,
        "data_source": "baostock",
        "adjust_type": "qfq",
        "minimum_samples": 1000,
        "pipeline_fingerprint": fingerprint,
        "training_policy": {
            "frequency": "daily",
            "window_calendar_days": 240,
            "as_of_cutoff": "signal_date_inclusive",
            "future_rows": "forbidden",
            "fundamental_source": "baostock_financial",
            "fundamental_announcement_join": "strictly_before_signal_date",
            "fundamental_missing_values": "zero_after_point_in_time_join",
        },
    }

    def fake_load_version_artifact(session, *, version_id, expected_state, **kwargs):
        assert kwargs["owner_id"] == owner_id
        assert kwargs["pool_id"] == pool_id
        assert kwargs["horizon_days"] == horizon
        assert expected_state in {"candidate", "champion"}
        return dict(model)

    monkeypatch.setattr(
        model_lifecycle_comparison, "_load_version_artifact",
        fake_load_version_artifact,
    )

    with factory.begin() as session:
        session.execute(text("""
            INSERT INTO app_users(id,email,username,password_hash,role,is_active,
                                  failed_login_count,created_at,updated_at)
            VALUES (:id,:email,:username,'test-hash','user',1,0,NOW(6),NOW(6))
        """), {
            "id": owner_id,
            "email": f"{owner_id}@paired.test",
            "username": f"paired-{owner_id[:8]}",
        })
        for model_version, state in (
            ("paired-candidate-" + uuid.uuid4().hex[:8], "candidate"),
            ("paired-incumbent-" + uuid.uuid4().hex[:8], "champion"),
        ):
            session.execute(text("""
                INSERT INTO ml_stock_pool_model_versions
                  (owner_id,pool_id,horizon_days,model_version,artifact_path,
                   artifact_sha256,evaluation_json,closed_trades,state)
                VALUES (:owner,:pool,:horizon,:version,:path,:sha,'{}',35,:state)
            """), {
                "owner": owner_id, "pool": pool_id, "horizon": horizon,
                "version": model_version, "path": artifact_path,
                "sha": "a" * 64, "state": state,
            })
            version_id = int(session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one())
            if state == "candidate":
                candidate_id = version_id
            else:
                incumbent_id = version_id
        session.execute(text("""
            INSERT INTO ml_stock_pool_model_lifecycle
              (owner_id,pool_id,horizon_days,champion_version_id,
               candidate_version_id,rollout_state)
            VALUES (:owner,:pool,:horizon,:incumbent,:candidate,'shadow')
        """), {
            "owner": owner_id, "pool": pool_id, "horizon": horizon,
            "incumbent": incumbent_id, "candidate": candidate_id,
        })

    args = {
        "owner_id": owner_id,
        "pool_id": pool_id,
        "horizon_days": horizon,
        "candidate_version_id": candidate_id,
        "incumbent_version_id": incumbent_id,
        "common_start_date": date(2026, 12, 21),
        "initial_cash": Decimal("100000.0000"),
    }
    try:
        created = model_lifecycle_comparison.create_paired_comparison_run(**args)
        replay = model_lifecycle_comparison.create_paired_comparison_run(**args)
        assert created["status"] == "preparing"
        assert created["idempotent_replay"] is False
        assert replay["idempotent_replay"] is True
        assert replay["comparison_run_id"] == created["comparison_run_id"]
        assert created["accounts"]["candidate"]["initial_cash"] == "100000.0000"
        assert created["accounts"]["incumbent"]["initial_cash"] == "100000.0000"
        assert created["accounts"]["candidate"]["account_id"] != created["accounts"]["incumbent"]["account_id"]
        assert created["execution_fingerprint"] == replay["execution_fingerprint"]

        with factory() as session:
            account_ids = [
                created["accounts"]["candidate"]["account_id"],
                created["accounts"]["incumbent"]["account_id"],
            ]
            placeholders = {"a0": account_ids[0], "a1": account_ids[1]}
            counts = session.execute(text("""
                SELECT
                  (SELECT COUNT(*) FROM paper_accounts WHERE id IN (:a0,:a1)) AS accounts,
                  (SELECT COUNT(*) FROM paper_ledger_entries
                   WHERE account_id IN (:a0,:a1) AND event_type='deposit') AS opening_ledgers,
                  (SELECT COUNT(*) FROM app_user_paper_accounts
                   WHERE user_id=:owner AND account_id IN (:a0,:a1)) AS owner_bindings,
                  (SELECT COUNT(*) FROM ml_stock_pool_paired_comparison_accounts
                   WHERE comparison_run_id=:run) AS pair_bindings,
                  (SELECT COUNT(*) FROM paper_orders WHERE account_id IN (:a0,:a1)) AS orders,
                  (SELECT COUNT(*) FROM paper_fills WHERE account_id IN (:a0,:a1)) AS fills,
                  (SELECT COUNT(*) FROM paper_positions WHERE account_id IN (:a0,:a1)) AS positions
            """), {
                **placeholders, "owner": owner_id,
                "run": created["comparison_run_id"],
            }).mappings().one()
        assert int(counts["accounts"]) == 2
        assert int(counts["opening_ledgers"]) == 2
        assert int(counts["owner_bindings"]) == 2
        assert int(counts["pair_bindings"]) == 2
        assert int(counts["orders"]) == 0
        assert int(counts["fills"]) == 0
        assert int(counts["positions"]) == 0

        with pytest.raises(ModelLifecycleError, match="配置不同"):
            model_lifecycle_comparison.create_paired_comparison_run(
                **{**args, "initial_cash": Decimal("200000.0000")}
            )
    finally:
        with factory.begin() as session:
            session.execute(text("""
                DELETE FROM ml_stock_pool_paired_comparison_accounts
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
            session.execute(text("""
                DELETE FROM ml_stock_pool_paired_comparison_runs
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
            session.execute(text("""
                DELETE FROM paper_ledger_entries
                WHERE account_id IN (
                  SELECT account_id FROM app_user_paper_accounts WHERE user_id=:owner
                )
            """), {"owner": owner_id})
            session.execute(text("""
                DELETE FROM paper_accounts
                WHERE id IN (
                  SELECT account_id FROM app_user_paper_accounts WHERE user_id=:owner
                )
            """), {"owner": owner_id})
            session.execute(text("""
                DELETE FROM app_user_paper_accounts WHERE user_id=:owner
            """), {"owner": owner_id})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_versions
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
            session.execute(text("DELETE FROM app_users WHERE id=:owner"), {"owner": owner_id})
        engine.dispose()
