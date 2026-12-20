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
