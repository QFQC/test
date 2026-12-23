"""Real MySQL 8 concurrency regression for lifecycle idempotency.

Set STOCK1_TEST_MYSQL_URL to a disposable database whose V1.2.1 lifecycle
migrations have already been applied. The test creates and removes only rows
under a fresh UUID owner and a fresh 16-character pool identity.
"""
from __future__ import annotations

import hashlib
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ashare.ml import model_lifecycle


@pytest.mark.skipif(
    not os.getenv("STOCK1_TEST_MYSQL_URL"),
    reason="STOCK1_TEST_MYSQL_URL is not configured",
)
def test_mysql_repeatable_read_concurrent_shadow_start_replays_idempotently(tmp_path: Path, monkeypatch):
    url = os.environ["STOCK1_TEST_MYSQL_URL"]
    engine = create_engine(
        url,
        isolation_level="REPEATABLE READ",
        pool_pre_ping=True,
        pool_size=4,
        max_overflow=0,
    )
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("the lifecycle concurrency regression requires MySQL")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    owner_id = str(uuid.uuid4())
    pool_id = uuid.uuid4().hex[:16]
    horizon_days = 5
    artifact = tmp_path / "candidate.json"
    artifact.write_text('{"candidate":"mysql-concurrency-test"}', encoding="utf-8")
    artifact_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
    barrier = threading.Barrier(2)
    local = threading.local()
    original_prior_action = model_lifecycle._prior_action

    with factory.begin() as session:
        session.execute(text("""
            INSERT INTO ml_stock_pool_model_versions
              (owner_id,pool_id,horizon_days,model_version,artifact_path,
               artifact_sha256,evaluation_json,closed_trades,state)
            VALUES
              (:owner,:pool,:horizon,:version,:path,:sha,:evaluation,:trades,'candidate')
        """), {
            "owner": owner_id,
            "pool": pool_id,
            "horizon": horizon_days,
            "version": "mysql-concurrency-" + uuid.uuid4().hex[:12],
            "path": str(artifact),
            "sha": artifact_hash,
            "evaluation": "{}",
            "trades": 35,
        })
        candidate_id = session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()

    def synchronized_prior_action(session, *args, **kwargs):
        result = original_prior_action(session, *args, **kwargs)
        if not kwargs.get("current_read", False) and not getattr(local, "initial_read_done", False):
            local.initial_read_done = True
            # Both transactions have completed their first consistent read
            # before either can create/lock the lifecycle row.
            barrier.wait(timeout=20)
        return result

    monkeypatch.setattr(model_lifecycle, "_prior_action", synchronized_prior_action)

    def start_shadow():
        with factory() as session:
            result = model_lifecycle.begin_shadow_rollout(
                session,
                owner_id=owner_id,
                pool_id=pool_id,
                horizon_days=horizon_days,
                candidate_version_id=int(candidate_id),
            )
            session.commit()
            return result

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: start_shadow(), range(2)))

        assert sum(bool(item.get("idempotent_replay")) for item in results) == 1
        assert sum(item.get("state") == "shadow" for item in results) == 2
        with factory() as session:
            lifecycle = session.execute(text("""
                SELECT rollout_state,candidate_version_id
                FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days}).mappings().one()
            audit_count = session.execute(text("""
                SELECT COUNT(*) FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                  AND action='shadow_started'
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days}).scalar_one()
        assert lifecycle["rollout_state"] == "shadow"
        assert int(lifecycle["candidate_version_id"]) == int(candidate_id)
        assert int(audit_count) == 1
    finally:
        monkeypatch.setattr(model_lifecycle, "_prior_action", original_prior_action)
        with factory.begin() as session:
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_versions
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv("STOCK1_TEST_MYSQL_URL"),
    reason="STOCK1_TEST_MYSQL_URL is not configured",
)
def test_mysql_repeatable_read_concurrent_rollback_replays_without_second_transition(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STOCK1_MODEL_DIR", str(tmp_path))
    url = os.environ["STOCK1_TEST_MYSQL_URL"]
    engine = create_engine(
        url,
        isolation_level="REPEATABLE READ",
        pool_pre_ping=True,
        pool_size=4,
        max_overflow=0,
    )
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("the lifecycle concurrency regression requires MySQL")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    owner_id = str(uuid.uuid4())
    from ashare.ml.artifact_store import store_model_artifact
    from ashare.ml.stock_pool_pipeline import stock_pool_id, stock_pool_pipeline_fingerprint

    pool_codes = ["sh600000"]
    pool_id = stock_pool_id(pool_codes, owner_id)
    horizon_days = 10
    pipeline_fingerprint = stock_pool_pipeline_fingerprint(
        horizon=horizon_days, minimum_samples=100,
        data_source="baostock", adjust_type="qfq",
    )
    barrier = threading.Barrier(2)
    local = threading.local()
    original_prior_action = model_lifecycle._prior_action

    with factory.begin() as session:
        version_ids = []
        for model_version, state in (
            ("mysql-rollback-champion-" + uuid.uuid4().hex[:8], "champion"),
            ("mysql-rollback-previous-" + uuid.uuid4().hex[:8], "previous"),
        ):
            artifact_path, artifact_hash, artifact_version = store_model_artifact({
                "model_version": model_version,
                "owner_id": owner_id,
                "stock_pool_id": pool_id,
                "stock_pool": pool_codes,
                "horizon": horizon_days,
                "minimum_samples": 100,
                "data_source": "baostock",
                "adjust_type": "qfq",
                "pipeline_fingerprint": pipeline_fingerprint,
            }, owner_id=owner_id, pool_id=pool_id, horizon_days=horizon_days)
            session.execute(text("""
                INSERT INTO ml_stock_pool_model_versions
                  (owner_id,pool_id,horizon_days,model_version,artifact_path,
                   artifact_sha256,evaluation_json,closed_trades,state)
                VALUES
                  (:owner,:pool,:horizon,:version,:path,:sha,:evaluation,:trades,:state)
            """), {
                "owner": owner_id,
                "pool": pool_id,
                "horizon": horizon_days,
                "version": artifact_version,
                "path": str(artifact_path),
                "sha": artifact_hash,
                "evaluation": "{}",
                "trades": 35,
                "state": state,
            })
            version_ids.append(session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one())
        old_champion_id, previous_id = version_ids
        session.execute(text("""
            INSERT INTO ml_stock_pool_model_lifecycle
              (owner_id,pool_id,horizon_days,champion_version_id,
               previous_version_id,rollout_state)
            VALUES (:owner,:pool,:horizon,:champion,:previous,'active')
        """), {
            "owner": owner_id,
            "pool": pool_id,
            "horizon": horizon_days,
            "champion": old_champion_id,
            "previous": previous_id,
        })

    def synchronized_prior_action(session, *args, **kwargs):
        result = original_prior_action(session, *args, **kwargs)
        if not kwargs.get("current_read", False) and not getattr(local, "initial_read_done", False):
            local.initial_read_done = True
            barrier.wait(timeout=20)
        return result

    monkeypatch.setattr(model_lifecycle, "_prior_action", synchronized_prior_action)

    def rollback():
        with factory() as session:
            result = model_lifecycle.rollback_champion(
                session,
                owner_id=owner_id,
                pool_id=pool_id,
                horizon_days=horizon_days,
                reason="concurrent MySQL rollback replay",
                idempotency_key="same-mysql-rollback-key",
            )
            session.commit()
            return result

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: rollback(), range(2)))

        assert sum(bool(item.get("idempotent_replay")) for item in results) == 1
        assert sum(item.get("state") == "rolled_back" for item in results) == 2
        with factory() as session:
            lifecycle = session.execute(text("""
                SELECT rollout_state,champion_version_id,previous_version_id
                FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days}).mappings().one()
            states = session.execute(text("""
                SELECT id,state FROM ml_stock_pool_model_versions
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days}).mappings().all()
            audit_count = session.execute(text("""
                SELECT COUNT(*) FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                  AND action='rollback'
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days}).scalar_one()
        assert lifecycle["rollout_state"] == "rolled_back"
        assert int(lifecycle["champion_version_id"]) == int(previous_id)
        assert lifecycle["previous_version_id"] is None
        state_by_id = {int(row["id"]): row["state"] for row in states}
        assert state_by_id[int(old_champion_id)] == "rolled_back"
        assert state_by_id[int(previous_id)] == "champion"
        assert int(audit_count) == 1
    finally:
        monkeypatch.setattr(model_lifecycle, "_prior_action", original_prior_action)
        with factory.begin() as session:
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_versions
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
        engine.dispose()



@pytest.mark.skipif(
    not os.getenv("STOCK1_TEST_MYSQL_URL"),
    reason="STOCK1_TEST_MYSQL_URL is not configured",
)
def test_mysql_repeatable_read_concurrent_first_champion_promotion_replays_without_second_transition(
    tmp_path: Path,
):
    """Concurrent first-champion promotion of one shadow candidate must create one transition."""
    url = os.environ["STOCK1_TEST_MYSQL_URL"]
    engine = create_engine(
        url,
        isolation_level="REPEATABLE READ",
        pool_pre_ping=True,
        pool_size=4,
        max_overflow=0,
    )
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("the lifecycle concurrency regression requires MySQL")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    owner_id = str(uuid.uuid4())
    pool_id = uuid.uuid4().hex[:16]
    horizon_days = 5
    artifact = tmp_path / "promotion-model.json"
    artifact.write_text('{"candidate":"mysql-promotion-concurrency-test"}', encoding="utf-8")
    artifact_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
    start_barrier = threading.Barrier(2)

    with factory.begin() as session:
        version_ids = []
        for model_version, state in (
            ("mysql-promotion-candidate-" + uuid.uuid4().hex[:8], "candidate"),
        ):
            session.execute(text("""
                INSERT INTO ml_stock_pool_model_versions
                  (owner_id,pool_id,horizon_days,model_version,artifact_path,
                   artifact_sha256,evaluation_json,closed_trades,state)
                VALUES
                  (:owner,:pool,:horizon,:version,:path,:sha,:evaluation,:trades,:state)
            """), {
                "owner": owner_id,
                "pool": pool_id,
                "horizon": horizon_days,
                "version": model_version,
                "path": str(artifact),
                "sha": artifact_hash,
                "evaluation": "{}",
                "trades": 35,
                "state": state,
            })
            version_ids.append(session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one())
        candidate_id = version_ids[0]
        session.execute(text("""
            INSERT INTO ml_stock_pool_model_lifecycle
              (owner_id,pool_id,horizon_days,candidate_version_id,rollout_state)
            VALUES (:owner,:pool,:horizon,:candidate,'shadow')
        """), {
            "owner": owner_id,
            "pool": pool_id,
            "horizon": horizon_days,
            "candidate": candidate_id,
        })

    observation = {
        "data_quality_passed": True,
        "execution_healthy": True,
        "observation_days": 20,
        "mark_to_market": True,
        "source": "verified_paper_ledger_and_daily_bars",
        "closed_trades": 35,
        "sharpe_ratio": 1.1,
        "net_return": 0.08,
        "max_drawdown": 0.12,
    }

    def promote():
        start_barrier.wait(timeout=20)
        with factory() as session:
            result = model_lifecycle.complete_shadow_rollout(
                session,
                owner_id=owner_id,
                pool_id=pool_id,
                horizon_days=horizon_days,
                observation=observation,
                expected_candidate_version_id=int(candidate_id),
                reason="concurrent MySQL promotion replay test",
            )
            session.commit()
            return result

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: promote(), range(2)))

        assert sum(bool(item.get("idempotent_replay")) for item in results) == 1
        assert sum(item.get("state") == "active" for item in results) == 2
        with factory() as session:
            lifecycle = session.execute(text("""
                SELECT rollout_state,champion_version_id,previous_version_id,
                       candidate_version_id
                FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {
                "owner": owner_id, "pool": pool_id, "horizon": horizon_days,
            }).mappings().one()
            states = session.execute(text("""
                SELECT id,state FROM ml_stock_pool_model_versions
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {
                "owner": owner_id, "pool": pool_id, "horizon": horizon_days,
            }).mappings().all()
            audit_count = session.execute(text("""
                SELECT COUNT(*) FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                  AND action='promoted'
            """), {
                "owner": owner_id, "pool": pool_id, "horizon": horizon_days,
            }).scalar_one()
        assert lifecycle["rollout_state"] == "active"
        assert int(lifecycle["champion_version_id"]) == int(candidate_id)
        assert lifecycle["previous_version_id"] is None
        assert lifecycle["candidate_version_id"] is None
        state_by_id = {int(row["id"]): row["state"] for row in states}
        assert state_by_id[int(candidate_id)] == "champion"
        assert int(audit_count) == 1
    finally:
        with factory.begin() as session:
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_versions
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
        engine.dispose()



@pytest.mark.skipif(
    not os.getenv("STOCK1_TEST_MYSQL_URL"),
    reason="STOCK1_TEST_MYSQL_URL is not configured",
)
def test_mysql_repeatable_read_concurrent_promotion_observation_completion_is_idempotent(
    tmp_path: Path, monkeypatch,
):
    """Concurrent first-champion probation completion must be recorded exactly once."""
    url = os.environ["STOCK1_TEST_MYSQL_URL"]
    engine = create_engine(
        url,
        isolation_level="REPEATABLE READ",
        pool_pre_ping=True,
        pool_size=4,
        max_overflow=0,
    )
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("the lifecycle concurrency regression requires MySQL")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    owner_id = str(uuid.uuid4())
    pool_id = uuid.uuid4().hex[:16]
    horizon_days = 5
    artifact = tmp_path / "promotion-observation-model.json"
    artifact.write_text('{"model":"mysql-promotion-observation-concurrency"}', encoding="utf-8")
    artifact_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
    barrier = threading.Barrier(2)
    local = threading.local()
    original_prior_action = model_lifecycle._prior_action

    with factory.begin() as session:
        version_ids = []
        for model_version, state in (
            ("mysql-observation-champion-" + uuid.uuid4().hex[:8], "champion"),
        ):
            session.execute(text("""
                INSERT INTO ml_stock_pool_model_versions
                  (owner_id,pool_id,horizon_days,model_version,artifact_path,
                   artifact_sha256,evaluation_json,closed_trades,state)
                VALUES
                  (:owner,:pool,:horizon,:version,:path,:sha,:evaluation,:trades,:state)
            """), {
                "owner": owner_id,
                "pool": pool_id,
                "horizon": horizon_days,
                "version": model_version,
                "path": str(artifact),
                "sha": artifact_hash,
                "evaluation": "{}",
                "trades": 35,
                "state": state,
            })
            version_ids.append(session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one())
        champion_id = version_ids[0]
        previous_id = None
        session.execute(text("""
            INSERT INTO ml_stock_pool_model_lifecycle
              (owner_id,pool_id,horizon_days,champion_version_id,
               previous_version_id,rollout_state)
            VALUES (:owner,:pool,:horizon,:champion,:previous,'active')
        """), {
            "owner": owner_id,
            "pool": pool_id,
            "horizon": horizon_days,
            "champion": champion_id,
            "previous": previous_id,
        })

    def synchronized_prior_action(session, *args, **kwargs):
        result = original_prior_action(session, *args, **kwargs)
        if not kwargs.get("current_read", False) and not getattr(local, "initial_read_done", False):
            local.initial_read_done = True
            # Force both REPEATABLE READ transactions to observe the absent
            # idempotency row before either can lock and finalize the lifecycle.
            barrier.wait(timeout=20)
        return result

    monkeypatch.setattr(model_lifecycle, "_prior_action", synchronized_prior_action)
    observation = {
        "data_quality_passed": True,
        "execution_healthy": True,
        "mark_to_market": True,
        "source": "verified_paper_ledger_and_daily_bars",
        "observation_days": 20,
        "closed_trades": 35,
        "net_return": 0.08,
        "sharpe_ratio": 1.1,
        "max_drawdown": 0.12,
    }

    def complete_observation():
        with factory() as session:
            result = model_lifecycle.complete_champion_observation(
                session,
                owner_id=owner_id,
                pool_id=pool_id,
                horizon_days=horizon_days,
                expected_champion_version_id=int(champion_id),
                expected_previous_version_id=previous_id,
                observation=observation,
                reason="concurrent MySQL promotion observation completion test",
            )
            session.commit()
            return result

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: complete_observation(), range(2)))

        assert sum(bool(item.get("idempotent_replay")) for item in results) == 1
        assert sum(item.get("state") == "active" for item in results) == 2
        with factory() as session:
            lifecycle = session.execute(text("""
                SELECT rollout_state,champion_version_id,previous_version_id
                FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {
                "owner": owner_id, "pool": pool_id, "horizon": horizon_days,
            }).mappings().one()
            audit_count = session.execute(text("""
                SELECT COUNT(*) FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                  AND action='promotion_observation_done'
            """), {
                "owner": owner_id, "pool": pool_id, "horizon": horizon_days,
            }).scalar_one()
        assert lifecycle["rollout_state"] == "active"
        assert int(lifecycle["champion_version_id"]) == int(champion_id)
        assert lifecycle["previous_version_id"] is None
        assert int(audit_count) == 1
    finally:
        monkeypatch.setattr(model_lifecycle, "_prior_action", original_prior_action)
        with factory.begin() as session:
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_versions
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon_days})
        engine.dispose()
