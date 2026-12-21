"""MySQL integration coverage for paired comparison account provisioning."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ashare.ml import model_lifecycle_comparison
from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint
from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope


@pytest.mark.skipif(
    not os.getenv("STOCK1_TEST_MYSQL_URL"),
    reason="STOCK1_TEST_MYSQL_URL is not configured",
)
def test_paired_comparison_provisioning_reuses_fresh_candidate_and_creates_incumbent_atomically(monkeypatch):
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
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    owner_id = str(uuid.uuid4())
    pool_id = uuid.uuid4().hex[:16]
    horizon = 5
    candidate_id = None
    incumbent_id = None
    candidate_account_id = str(uuid.uuid4())
    baseline_account_id = None
    with factory.begin() as calendar_session:
        as_of = date.today()
        trade_dates = calendar_session.execute(text("""
            SELECT trade_date FROM trade_calendar
            WHERE market='cn' AND is_open=1 AND trade_date<=:as_of
            ORDER BY trade_date DESC LIMIT 20
        """), {"as_of": as_of}).scalars().all()
        if len(trade_dates) < 20:
            # The CI MySQL database is disposable and may contain only the
            # single calendar row used by the API bootstrap smoke test. Seed
            # isolated weekday calendar fixtures so this integration test
            # exercises the full 20-day evidence gate instead of silently skip.
            day = as_of
            seeded = 0
            while seeded < 60:
                if day.weekday() < 5:
                    calendar_session.execute(text("""
                        INSERT IGNORE INTO trade_calendar
                          (market,trade_date,is_open,source)
                        VALUES ('cn',:trade_date,1,'paired_ci_fixture')
                    """), {"trade_date": day})
                    seeded += 1
                day -= timedelta(days=1)
            trade_dates = calendar_session.execute(text("""
                SELECT trade_date FROM trade_calendar
                WHERE market='cn' AND is_open=1 AND trade_date<=:as_of
                ORDER BY trade_date DESC LIMIT 20
            """), {"as_of": as_of}).scalars().all()
    if len(trade_dates) < 20:
        engine.dispose()
        pytest.fail("paired MySQL fixture could not establish 20 open CN trade-calendar dates")
    trade_dates = sorted(trade_dates)
    start_date = trade_dates[0]
    trade_date = trade_dates[-1]
    initial_cash = Decimal("100000.0000")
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
        "stock_pool": ["sh600000", "sz000001"],
        "deployment_params": {"top_n": 5, "min_probability": 0.6},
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

    monkeypatch.setattr(model_lifecycle_comparison, "_load_version_artifact", fake_load_version_artifact)

    try:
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
                    "version": model_version, "path": "/tmp/paired-model.json",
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
                   candidate_version_id,rollout_state,rollout_started_at)
                VALUES (:owner,:pool,:horizon,:incumbent,:candidate,'shadow',:started)
            """), {
                "owner": owner_id, "pool": pool_id, "horizon": horizon,
                "incumbent": incumbent_id, "candidate": candidate_id,
                "started": datetime.combine(start_date, datetime.min.time()),
            })
            session.execute(text("""
                INSERT INTO paper_accounts
                  (id,name,currency,initial_cash,cash_balance,reserved_cash,status,
                   version,created_at,updated_at)
                VALUES (:id,'candidate rollout','CNY',:cash,:cash,0,'active',1,NOW(6),NOW(6))
            """), {"id": candidate_account_id, "cash": initial_cash})
            session.execute(text("""
                INSERT INTO paper_ledger_entries
                  (id,account_id,idempotency_key,event_type,reference_id,amount,balance_after,created_at)
                VALUES (:id,:account,:key,'deposit',:reference,:cash,:cash,NOW(6))
            """), {
                "id": str(uuid.uuid4()), "account": candidate_account_id,
                "key": f"account-opening:{candidate_account_id}",
                "reference": candidate_account_id, "cash": initial_cash,
            })
            session.execute(text("""
                INSERT INTO app_user_paper_accounts(user_id,account_id,created_at)
                VALUES (:owner,:account,NOW(6))
            """), {"owner": owner_id, "account": candidate_account_id})
            session.execute(text("""
                INSERT INTO ml_stock_pool_rollout_accounts
                  (owner_id,pool_id,horizon_days,candidate_version_id,account_id,
                   market_source,adjust_type)
                VALUES (:owner,:pool,:horizon,:candidate,:account,'baostock','qfq')
            """), {
                "owner": owner_id, "pool": pool_id, "horizon": horizon,
                "candidate": candidate_id, "account": candidate_account_id,
            })

        args = {
            "owner_id": owner_id,
            "pool_id": pool_id,
            "horizon_days": horizon,
            "candidate_version_id": candidate_id,
            "candidate_account_id": candidate_account_id,
            "common_start_date": start_date,
        }
        with factory.begin() as session:
            created = model_lifecycle_comparison.provision_paired_comparison_run(session, **args)
        with factory.begin() as session:
            session.execute(text("""
                UPDATE paper_accounts
                SET last_execution_date=:trade_date,created_at=:created_at,updated_at=:created_at
                WHERE id IN (:candidate,:baseline)
            """), {
                "trade_date": trade_date, "created_at": datetime.combine(start_date, datetime.min.time()),
                "candidate": candidate_account_id,
                "baseline": created["accounts"]["incumbent"]["account_id"],
            })
            session.execute(text("""
                UPDATE paper_ledger_entries
                SET created_at=:created_at
                WHERE account_id IN (:candidate,:baseline)
                  AND idempotency_key LIKE 'account-opening:%'
            """), {
                "created_at": datetime.combine(start_date, datetime.min.time()),
                "candidate": candidate_account_id,
                "baseline": created["accounts"]["incumbent"]["account_id"],
            })
        with factory.begin() as session:
            replay = model_lifecycle_comparison.provision_paired_comparison_run(session, **args)
        assert created["status"] == "preparing"
        assert created["idempotent_replay"] is False
        assert replay["idempotent_replay"] is True
        assert replay["comparison_run_id"] == created["comparison_run_id"]
        assert created["accounts"]["candidate"]["account_id"] == candidate_account_id
        assert created["accounts"]["incumbent"]["account_id"] != candidate_account_id
        assert created["accounts"]["candidate"]["initial_cash"] == "100000.0000"
        assert created["accounts"]["incumbent"]["initial_cash"] == "100000.0000"

        expected_execution_contract = {
            "contract_version": "stock1-paper-execution-v1",
            "pipeline_fingerprint": fingerprint,
            "stock_pool_sha256": hashlib.sha256(json.dumps(
                sorted(model["stock_pool"]), separators=(",", ":"), ensure_ascii=True,
            ).encode("utf-8")).hexdigest(),
            "deployment_params": model["deployment_params"],
            "market_source": "baostock",
            "signal_adjust_type": "qfq",
            "nav_adjust_type": "none",
            "price_limit_provider": "baostock",
            "price_limit_bar_source": "baostock",
            "order_type": "limit",
            "t_plus_one": True,
            "buy_lot_size": 100,
            "max_participation_rate": "0.05",
            "max_single_stock_weight": "0.20",
            "commission_rate": "0.0003",
            "minimum_commission": "5",
            "stamp_duty_rate": "0.0005",
            "transfer_fee_rate": "0.00001",
            "slippage_rate": "0.001",
        }
        expected_execution_fingerprint = hashlib.sha256(json.dumps(
            expected_execution_contract, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        assert created["execution_fingerprint"] == expected_execution_fingerprint
        assert replay["execution_fingerprint"] == expected_execution_fingerprint

        with factory() as session:
            baseline_account_id = created["accounts"]["incumbent"]["account_id"]
            counts = session.execute(text("""
                SELECT
                  (SELECT COUNT(*) FROM paper_accounts WHERE id IN (:candidate,:baseline)) AS accounts,
                  (SELECT COUNT(*) FROM paper_ledger_entries
                   WHERE account_id IN (:candidate,:baseline) AND event_type='deposit') AS opening_ledgers,
                  (SELECT COUNT(*) FROM app_user_paper_accounts
                   WHERE user_id=:owner AND account_id IN (:candidate,:baseline)) AS owner_bindings,
                  (SELECT COUNT(*) FROM ml_stock_pool_paired_comparison_accounts
                   WHERE comparison_run_id=:run) AS pair_bindings,
                  (SELECT COUNT(*) FROM paper_orders WHERE account_id IN (:candidate,:baseline)) AS orders,
                  (SELECT COUNT(*) FROM paper_fills WHERE account_id IN (:candidate,:baseline)) AS fills,
                  (SELECT COUNT(*) FROM paper_positions WHERE account_id IN (:candidate,:baseline)) AS positions
            """), {
                "candidate": candidate_account_id, "baseline": baseline_account_id,
                "owner": owner_id, "run": created["comparison_run_id"],
            }).mappings().one()
        assert int(counts["accounts"]) == 2
        assert int(counts["opening_ledgers"]) == 2
        assert int(counts["owner_bindings"]) == 2
        assert int(counts["pair_bindings"]) == 2
        assert int(counts["orders"]) == 0
        assert int(counts["fills"]) == 0
        assert int(counts["positions"]) == 0

        from ashare.ml.model_lifecycle_nav import reconstruct_daily_nav

        def rebuild_evidence(account_id, role, version_id, market_hash):
            with factory() as session:
                rebuilt = reconstruct_daily_nav(
                    session, account_id=account_id, trade_date=trade_date,
                    source="baostock", adjust_type="none", limit_source="baostock",
                    market_input_sha256=market_hash,
                    paired_comparison_run_id=created["comparison_run_id"],
                    paired_role=role, paired_model_version_id=version_id,
                )
            return {
                "account_id": account_id,
                "trade_date": trade_date,
                "data_quality_passed": rebuilt["data_quality_passed"],
                "ledger_reconciled": rebuilt["ledger_reconciled"],
                "execution_complete": rebuilt["execution_complete"],
                "external_cash_flow_count": rebuilt["external_cash_flow_count"],
                "unattributed_order_count": rebuilt["unattributed_order_count"],
                "invalid_fee_count": rebuilt["invalid_fee_count"],
                "initial_cash": rebuilt["initial_cash"],
                "cash": rebuilt["cash"],
                "market_value": rebuilt["market_value"],
                "nav": rebuilt["nav"],
                "execution_fingerprint": created["execution_fingerprint"],
                "input_sha256": rebuilt["input_sha256"],
                "market_input_sha256": rebuilt["market_input_sha256"],
                "ledger_sha256": rebuilt["ledger_sha256"],
            }

        candidate_evidence = rebuild_evidence(
            candidate_account_id, "candidate", candidate_id, "a" * 64,
        )
        incumbent_evidence = rebuild_evidence(
            baseline_account_id, "incumbent", incumbent_id, "a" * 64,
        )
        assert candidate_evidence["input_sha256"] != incumbent_evidence["input_sha256"]
        assert candidate_evidence["ledger_sha256"] != incumbent_evidence["ledger_sha256"]
        assert candidate_evidence["market_input_sha256"] == incumbent_evidence["market_input_sha256"]
        with factory.begin() as session:
            nav_written = model_lifecycle_comparison.record_paired_nav(
                session,
                comparison_run_id=created["comparison_run_id"],
                trade_date=trade_date,
                candidate_evidence=candidate_evidence,
                incumbent_evidence=incumbent_evidence,
            )
        with factory.begin() as session:
            nav_replay = model_lifecycle_comparison.record_paired_nav(
                session,
                comparison_run_id=created["comparison_run_id"],
                trade_date=trade_date,
                candidate_evidence=candidate_evidence,
                incumbent_evidence=incumbent_evidence,
            )
        assert nav_written["status"] == "running"
        assert nav_written["idempotent_replay"] is False
        assert nav_replay["idempotent_replay"] is True

        # Backfill the other 19 complete paired dates under the same run. The
        # last date above is produced by the real ledger/NAV reconstruction path;
        # these earlier rows isolate the MySQL paired-evidence loader/domain guard.
        with factory.begin() as session:
            for paired_date in trade_dates[:-1]:
                session.execute(text("""
                    INSERT INTO ml_stock_pool_paired_comparison_nav
                      (comparison_run_id,trade_date,candidate_role,candidate_account_id,
                       incumbent_role,incumbent_account_id,candidate_cash,candidate_market_value,
                       candidate_nav,incumbent_cash,incumbent_market_value,incumbent_nav,
                       execution_fingerprint,candidate_input_sha256,incumbent_input_sha256,
                       market_input_sha256,candidate_ledger_sha256,incumbent_ledger_sha256,created_at)
                    VALUES
                      (:run,:trade_date,'candidate',:candidate,'incumbent',:incumbent,
                       :cash,0,:cash,:cash,0,:cash,:fingerprint,:candidate_input,
                       :incumbent_input,:market_input,:candidate_ledger,:incumbent_ledger,NOW(6))
                """), {
                    "run": created["comparison_run_id"],
                    "trade_date": paired_date,
                    "candidate": candidate_account_id,
                    "incumbent": baseline_account_id,
                    "cash": initial_cash,
                    "fingerprint": created["execution_fingerprint"],
                    "candidate_input": hashlib.sha256(
                        f"candidate:{paired_date.isoformat()}".encode()
                    ).hexdigest(),
                    "incumbent_input": hashlib.sha256(
                        f"incumbent:{paired_date.isoformat()}".encode()
                    ).hexdigest(),
                    "market_input": hashlib.sha256(
                        f"market:{paired_date.isoformat()}".encode()
                    ).hexdigest(),
                    "candidate_ledger": hashlib.sha256(
                        f"candidate-ledger:{paired_date.isoformat()}".encode()
                    ).hexdigest(),
                    "incumbent_ledger": hashlib.sha256(
                        f"incumbent-ledger:{paired_date.isoformat()}".encode()
                    ).hexdigest(),
                })

        with factory.begin() as session:
            paired_metrics = model_lifecycle_comparison.load_paired_comparison_metrics(
                session,
                comparison_run_id=created["comparison_run_id"],
                through_trade_date=trade_date,
                minimum_observations=20,
            )
            from ashare.ml import model_lifecycle
            verified = model_lifecycle._require_paired_comparison_evidence(
                session,
                {"paired_comparison": {
                    "comparison_run_id": created["comparison_run_id"],
                    "through_trade_date": trade_date.isoformat(),
                }},
                owner_id=owner_id, pool_id=pool_id, horizon_days=horizon,
                candidate_version_id=candidate_id, incumbent_version_id=incumbent_id,
                lifecycle_state="shadow",
            )
        assert paired_metrics["relative_gate"]["passed"] is True
        assert verified["relative_gate"]["passed"] is True
        assert verified["candidate_version_id"] == candidate_id
        assert verified["incumbent_version_id"] == incumbent_id
        assert verified["through_trade_date"] == trade_date.isoformat()

        from ashare.ml import model_lifecycle
        lifecycle_stage = {"promoted": False}

        def fake_version(_session, version_id, *_args, **_kwargs):
            version_id = int(version_id)
            if version_id == int(candidate_id):
                return {
                    "id": candidate_id,
                    "state": "champion" if lifecycle_stage["promoted"] else "candidate",
                }
            if version_id == int(incumbent_id):
                return {
                    "id": incumbent_id,
                    "state": "previous" if lifecycle_stage["promoted"] else "champion",
                }
            raise AssertionError("unexpected model version lookup")

        monkeypatch.setattr(model_lifecycle, "_version", fake_version)
        promotion_observation = {
            "data_quality_passed": True,
            "execution_healthy": True,
            "observation_days": 20,
            "closed_trades": 35,
            "sharpe_ratio": 1.0,
            "net_return": 0.10,
            "max_drawdown": 0.10,
            "mark_to_market": True,
            "source": "verified_paper_ledger_and_daily_bars",
            "paired_comparison": {
                "comparison_run_id": created["comparison_run_id"],
                "through_trade_date": trade_date.isoformat(),
            },
        }
        with factory.begin() as session:
            promoted = model_lifecycle.complete_shadow_rollout(
                session, owner_id=owner_id, pool_id=pool_id,
                horizon_days=horizon, observation=promotion_observation,
                expected_candidate_version_id=candidate_id,
            )
        lifecycle_stage["promoted"] = True
        assert promoted["state"] == "active"
        assert promoted["champion_version_id"] == candidate_id
        assert promoted["previous_version_id"] == incumbent_id

        with factory.begin() as session:
            observed = model_lifecycle.complete_champion_observation(
                session, owner_id=owner_id, pool_id=pool_id,
                horizon_days=horizon,
                expected_champion_version_id=candidate_id,
                expected_previous_version_id=incumbent_id,
                observation=promotion_observation,
            )
            session.execute(text("""
                UPDATE ml_stock_pool_paired_comparison_runs
                SET status='completed',updated_at=NOW(6)
                WHERE id=:run AND status='running'
            """), {"run": created["comparison_run_id"]})
        assert observed["state"] == "active"
        with factory() as session:
            lifecycle_state = session.execute(text("""
                SELECT rollout_state,champion_version_id,previous_version_id
                FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon}).mappings().one()
            paired_status = session.execute(text("""
                SELECT status FROM ml_stock_pool_paired_comparison_runs WHERE id=:run
            """), {"run": created["comparison_run_id"]}).scalar_one()
        assert lifecycle_state["rollout_state"] == "active"
        assert int(lifecycle_state["champion_version_id"]) == int(candidate_id)
        assert lifecycle_state["previous_version_id"] is None
        assert paired_status == "completed"

        mismatched_market = rebuild_evidence(
            baseline_account_id, "incumbent", incumbent_id, "9" * 64,
        )
        with factory.begin() as session:
            with pytest.raises(ModelLifecycleError, match="共同市场输入指纹"):
                model_lifecycle_comparison.record_paired_nav(
                    session,
                    comparison_run_id=created["comparison_run_id"],
                    trade_date=trade_date,
                    candidate_evidence=candidate_evidence,
                    incumbent_evidence=mismatched_market,
                )

        with factory() as session:
            nav_count = session.execute(text("""
                SELECT COUNT(*) FROM ml_stock_pool_paired_comparison_nav
                WHERE comparison_run_id=:run AND trade_date=:trade_date
            """), {"run": created["comparison_run_id"], "trade_date": trade_date}).scalar_one()
        assert int(nav_count) == 20

        with factory() as session:
            with pytest.raises(ValueError, match="paired comparison"):
                _assert_rollout_manual_mutation_scope(
                    session, candidate_account_id, candidate_id,
                )
            with pytest.raises(ValueError, match="paired comparison"):
                _assert_rollout_manual_mutation_scope(
                    session, baseline_account_id, None,
                )

        assert replay["accounts"]["candidate"]["account_id"] == candidate_account_id
    finally:
        with factory.begin() as session:
            session.execute(text("""
                DELETE FROM ml_stock_pool_paired_comparison_nav
                WHERE comparison_run_id IN (
                  SELECT id FROM ml_stock_pool_paired_comparison_runs
                  WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                )
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
            session.execute(text("""
                DELETE FROM ml_stock_pool_paired_comparison_accounts
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
            session.execute(text("""
                DELETE FROM ml_stock_pool_paired_comparison_runs
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
            session.execute(text("""
                DELETE FROM ml_stock_pool_rollout_accounts
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
            session.execute(text("""
                DELETE FROM paper_ledger_entries
                WHERE account_id IN (
                  SELECT account_id FROM app_user_paper_accounts WHERE user_id=:owner
                )
            """), {"owner": owner_id})
            # Remove the ownership edge before deleting its referenced accounts.
            session.execute(text("DELETE FROM app_user_paper_accounts WHERE user_id=:owner"), {"owner": owner_id})
            session.execute(text("""
                DELETE FROM paper_accounts
                WHERE id=:candidate OR (:baseline IS NOT NULL AND id=:baseline)
            """), {"candidate": candidate_account_id, "baseline": baseline_account_id})
            session.execute(text("""
                DELETE FROM trade_calendar
                WHERE market='cn' AND source='paired_ci_fixture'
            """))
            # Audit rows reference model versions through foreign keys; remove
            # the owner/pool-scoped audit history before deleting its versions.
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
            """), {"owner": owner_id, "pool": pool_id, "horizon": horizon})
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


def test_paired_non_regression_passes_equal_or_better_metrics_on_same_dates():
    dates = [date(2026, 12, day) for day in (1, 2, 3)]
    metrics = {"net_return": 0.05, "sharpe_ratio": 1.2, "max_drawdown": 0.10}
    result = model_lifecycle_comparison.assess_paired_non_regression(
        candidate_metrics={**metrics, "net_return": 0.06, "sharpe_ratio": 1.3, "max_drawdown": 0.09},
        incumbent_metrics=metrics,
        candidate_trade_dates=dates,
        incumbent_trade_dates=dates,
        initial_cash="100000.0000",
        candidate_initial_cash=Decimal("100000"),
        incumbent_initial_cash=100000,
        expected_execution_fingerprint="a" * 64,
        candidate_execution_fingerprint="a" * 64,
        incumbent_execution_fingerprint="a" * 64,
        common_start_date=date(2026, 12, 1),
        minimum_observations=3,
    )
    assert result["passed"] is True
    assert result["regressions"] == []
    assert result["comparison_policy"] == "zero_tolerance_non_regression"


@pytest.mark.parametrize(
    ("candidate_metrics", "expected_regression"),
    [
        ({"net_return": 0.04, "sharpe_ratio": 1.2, "max_drawdown": 0.10}, "net_return"),
        ({"net_return": 0.05, "sharpe_ratio": 1.1, "max_drawdown": 0.10}, "sharpe_ratio"),
        ({"net_return": 0.05, "sharpe_ratio": 1.2, "max_drawdown": 0.11}, "max_drawdown"),
    ],
)
def test_paired_non_regression_fails_closed_on_each_relative_regression(candidate_metrics, expected_regression):
    dates = [date(2026, 12, day) for day in (1, 2, 3)]
    incumbent = {"net_return": 0.05, "sharpe_ratio": 1.2, "max_drawdown": 0.10}
    result = model_lifecycle_comparison.assess_paired_non_regression(
        candidate_metrics=candidate_metrics,
        incumbent_metrics=incumbent,
        candidate_trade_dates=dates,
        incumbent_trade_dates=dates,
        initial_cash=100000,
        candidate_initial_cash=100000,
        incumbent_initial_cash=100000,
        expected_execution_fingerprint="b" * 64,
        candidate_execution_fingerprint="b" * 64,
        incumbent_execution_fingerprint="b" * 64,
        common_start_date=date(2026, 12, 1),
        minimum_observations=3,
    )
    assert result["passed"] is False
    assert expected_regression in result["regressions"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"incumbent_trade_dates": [date(2026, 12, 1), date(2026, 12, 3), date(2026, 12, 4)]},
        {"candidate_initial_cash": 90000},
        {"incumbent_execution_fingerprint": "c" * 64},
        {"minimum_observations": 4},
        {"minimum_observations": 1},
        {"common_start_date": date(2026, 12, 2)},
        {"candidate_trade_dates": [date(2026, 12, 1), date(2026, 12, 1), date(2026, 12, 3)]},
    ],
)
def test_paired_non_regression_rejects_unpaired_or_incomplete_evidence(overrides):
    dates = [date(2026, 12, day) for day in (1, 2, 3)]
    args = {
        "candidate_metrics": {"net_return": 0.06, "sharpe_ratio": 1.3, "max_drawdown": 0.09},
        "incumbent_metrics": {"net_return": 0.05, "sharpe_ratio": 1.2, "max_drawdown": 0.10},
        "candidate_trade_dates": dates,
        "incumbent_trade_dates": dates,
        "initial_cash": 100000,
        "candidate_initial_cash": 100000,
        "incumbent_initial_cash": 100000,
        "expected_execution_fingerprint": "d" * 64,
        "candidate_execution_fingerprint": "d" * 64,
        "incumbent_execution_fingerprint": "d" * 64,
        "common_start_date": date(2026, 12, 1),
        "minimum_observations": 3,
    }
    with pytest.raises(ModelLifecycleError):
        model_lifecycle_comparison.assess_paired_non_regression(**{**args, **overrides})


def test_paired_non_regression_rejects_missing_and_non_finite_metrics():
    dates = [date(2026, 12, day) for day in (1, 2, 3)]
    incumbent = {"net_return": 0.05, "sharpe_ratio": 1.2, "max_drawdown": 0.10}
    with pytest.raises(ModelLifecycleError):
        model_lifecycle_comparison.assess_paired_non_regression(
            candidate_metrics={"net_return": float("nan"), "sharpe_ratio": 1.3, "max_drawdown": 0.09},
            incumbent_metrics=incumbent,
            candidate_trade_dates=dates,
            incumbent_trade_dates=dates,
            initial_cash=100000,
            candidate_initial_cash=100000,
            incumbent_initial_cash=100000,
            expected_execution_fingerprint="e" * 64,
            candidate_execution_fingerprint="e" * 64,
            incumbent_execution_fingerprint="e" * 64,
            common_start_date=date(2026, 12, 1),
            minimum_observations=3,
        )


def _valid_paired_nav_evidence(
    account_id, trade_date, fingerprint, ledger_hash,
    input_hash="a" * 64, market_input_hash="b" * 64,
):
    return {
        "account_id": account_id,
        "trade_date": trade_date,
        "initial_cash": "100000.0000",
        "cash": "60000.0000",
        "market_value": "45000.0000",
        "nav": "105000.0000",
        "data_quality_passed": True,
        "ledger_reconciled": True,
        "execution_complete": True,
        "external_cash_flow_count": 0,
        "unattributed_order_count": 0,
        "invalid_fee_count": 0,
        "execution_fingerprint": fingerprint,
        "input_sha256": input_hash,
        "market_input_sha256": market_input_hash,
        "ledger_sha256": ledger_hash,
    }


def test_normalize_paired_nav_requires_reconciled_same_day_zero_external_flow_evidence():
    trade_date = date(2026, 12, 21)
    evidence = _valid_paired_nav_evidence("account-candidate", trade_date, "b" * 64, "c" * 64)
    result = model_lifecycle_comparison._normalize_paired_nav_evidence(
        evidence,
        role="candidate",
        expected_account_id="account-candidate",
        trade_date=trade_date,
        expected_initial_cash=Decimal("100000.0000"),
        expected_execution_fingerprint="b" * 64,
    )
    assert result["nav"] == Decimal("105000.0000")
    assert result["cash"] + result["market_value"] == result["nav"]


@pytest.mark.parametrize(
    "change",
    [
        {"ledger_reconciled": False},
        {"data_quality_passed": False},
        {"execution_complete": False},
        {"external_cash_flow_count": 1},
        {"unattributed_order_count": 1},
        {"invalid_fee_count": 1},
        {"nav": "104999.0000"},
        {"initial_cash": "90000.0000"},
        {"execution_fingerprint": "d" * 64},
        {"input_sha256": "invalid"},
    ],
)
def test_normalize_paired_nav_fails_closed_on_untrusted_evidence(change):
    trade_date = date(2026, 12, 21)
    evidence = _valid_paired_nav_evidence("account-candidate", trade_date, "b" * 64, "c" * 64)
    evidence.update(change)
    with pytest.raises(ModelLifecycleError):
        model_lifecycle_comparison._normalize_paired_nav_evidence(
            evidence,
            role="candidate",
            expected_account_id="account-candidate",
            trade_date=trade_date,
            expected_initial_cash=Decimal("100000.0000"),
            expected_execution_fingerprint="b" * 64,
        )


def test_calculate_paired_nav_metrics_uses_initial_cash_as_first_peak_and_return_base():
    rows = [
        {"trade_date": date(2026, 1, day), "nav": nav}
        for day, nav in enumerate(
            [101000, 102000, 99000, 103000, 104000, 105000, 106000, 107000,
             108000, 109000, 110000, 111000, 112000, 113000, 114000, 115000,
             116000, 117000, 118000, 120000],
            start=1,
        )
    ]
    metrics = model_lifecycle_comparison._calculate_paired_nav_metrics(
        rows, initial_cash=Decimal("100000"), minimum_observations=20,
    )
    assert metrics["net_return"] == pytest.approx(0.20)
    assert metrics["max_drawdown"] == pytest.approx(3000 / 102000)
    assert metrics["observation_days"] == 20
    assert metrics["first_trade_date"] == "2026-01-01"
    assert metrics["last_trade_date"] == "2026-01-20"


@pytest.mark.parametrize(
    "bad_rows",
    [
        [{"trade_date": date(2026, 1, day), "nav": 100000} for day in range(1, 20)],
        [{"trade_date": date(2026, 1, day), "nav": 100000} for day in range(1, 20)]
        + [{"trade_date": date(2026, 1, 19), "nav": 100000}],
        [{"trade_date": date(2026, 1, day), "nav": 100000} for day in range(1, 20)]
        + [{"trade_date": date(2026, 1, 20), "nav": float("nan")}],
        [{"trade_date": date(2026, 1, day), "nav": 100000} for day in range(1, 20)]
        + [{"trade_date": date(2026, 1, 20), "nav": 0}],
    ],
)
def test_calculate_paired_nav_metrics_rejects_incomplete_or_invalid_rows(bad_rows):
    with pytest.raises(ModelLifecycleError):
        model_lifecycle_comparison._calculate_paired_nav_metrics(
            bad_rows, initial_cash=Decimal("100000"), minimum_observations=20,
        )


def test_calculate_paired_nav_metrics_includes_initial_cash_drawdown():
    rows = [
        {"trade_date": date(2026, 2, day), "nav": nav}
        for day, nav in enumerate([95000] + [96000] * 19, start=1)
    ]
    metrics = model_lifecycle_comparison._calculate_paired_nav_metrics(
        rows, initial_cash=Decimal("100000"), minimum_observations=20,
    )
    assert metrics["net_return"] == pytest.approx(-0.04)
    assert metrics["max_drawdown"] == pytest.approx(0.05)


def test_calculate_paired_nav_metrics_does_not_allow_lowering_the_20_day_floor():
    rows = [
        {"trade_date": date(2026, 3, day), "nav": 100000}
        for day in range(1, 21)
    ]
    with pytest.raises(ModelLifecycleError, match="20"):
        model_lifecycle_comparison._calculate_paired_nav_metrics(
            rows, initial_cash=Decimal("100000"), minimum_observations=19,
        )


def _verified_contract_model():
    return {
        "data_source": "baostock",
        "adjust_type": "qfq",
        "minimum_samples": 1000,
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(
            horizon=5, minimum_samples=1000, data_source="baostock", adjust_type="qfq",
        ),
        "stock_pool": ["sh600000", "sz000001"],
        "deployment_params": {"top_n": 5, "min_probability": 0.6},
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


def test_verified_execution_contract_pins_identical_universe_and_deployment_policy(monkeypatch):
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    candidate = _verified_contract_model()
    incumbent = _verified_contract_model()
    source, adjust_type, fingerprint = model_lifecycle_comparison._verified_execution_contract(
        candidate, incumbent, horizon_days=5,
    )
    assert source == "baostock"
    assert adjust_type == "qfq"
    assert len(fingerprint) == 64


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("stock_pool", ["sh600000"], "股票池成分不一致"),
        ("deployment_params", {"top_n": 3, "min_probability": 0.6}, "部署参数不一致"),
        ("deployment_params", {"top_n": 5, "min_probability": 0.7}, "部署参数不一致"),
        ("stock_pool", ["sh600000", "sh600000"], "存在重复证券"),
        ("deployment_params", {"top_n": True, "min_probability": 0.6}, "部署参数无效"),
    ],
)
def test_verified_execution_contract_rejects_unpaired_universe_or_policy(field,value,message,monkeypatch):
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")
    candidate = _verified_contract_model()
    incumbent = _verified_contract_model()
    incumbent[field] = value
    with pytest.raises(ModelLifecycleError, match=message):
        model_lifecycle_comparison._verified_execution_contract(
            candidate, incumbent, horizon_days=5,
        )


def test_paired_order_plan_digest_is_order_independent_and_strict():
    digest = model_lifecycle_comparison.paired_order_plan_sha256([
        {"code":"sz000001","side":"buy","quantity":100,"limit_price":Decimal("10.1234")},
        {"code":"sh600000","side":"sell","quantity":200,"limit_price":Decimal("11.0000")},
    ])
    reordered = model_lifecycle_comparison.paired_order_plan_sha256([
        {"code":"sh600000","side":"sell","quantity":200,"limit_price":Decimal("11")},
        {"code":"sz000001","side":"buy","quantity":100,"limit_price":Decimal("10.1234")},
    ])
    assert digest == reordered
    with pytest.raises(ModelLifecycleError):
        model_lifecycle_comparison.paired_order_plan_sha256([
            {"code":"sh600000","side":"buy","quantity":0,"limit_price":"10"},
        ])


def test_paired_order_batch_state_transitions_are_idempotent_on_mysql(monkeypatch):
    mysql_url = os.getenv("STOCK1_TEST_MYSQL_URL")
    if not mysql_url:
        pytest.skip("paired order batch requires STOCK1_TEST_MYSQL_URL")
    engine = create_engine(
        mysql_url,
        isolation_level="REPEATABLE READ",
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=0,
    )
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("paired order batch requires MySQL 8")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    owner_id = str(uuid.uuid4())
    pool_id = uuid.uuid4().hex[:16]
    trade_date = date(2026, 12, 22)
    run_id = None
    try:
        with factory.begin() as session:
            session.execute(text("""
                INSERT INTO app_users(id,email,username,password_hash,role,is_active,
                                      failed_login_count,created_at,updated_at)
                VALUES (:id,:email,:username,'test-hash','user',1,0,NOW(6),NOW(6))
            """), {"id":owner_id,"email":f"{owner_id}@batch.test","username":f"batch-{owner_id[:8]}"})
            version_ids=[]
            for state in ("candidate","champion"):
                session.execute(text("""
                    INSERT INTO ml_stock_pool_model_versions
                      (owner_id,pool_id,horizon_days,model_version,artifact_path,
                       artifact_sha256,evaluation_json,closed_trades,state)
                    VALUES (:owner,:pool,5,:version,'/tmp/batch.json',:sha,'{}',35,:state)
                """), {"owner":owner_id,"pool":pool_id,"version":f"batch-{state}-{uuid.uuid4().hex[:6]}",
                       "sha":"a"*64,"state":state})
                version_ids.append(int(session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()))
            session.execute(text("""
                INSERT INTO ml_stock_pool_model_lifecycle
                  (owner_id,pool_id,horizon_days,champion_version_id,candidate_version_id,
                   rollout_state,rollout_started_at)
                VALUES (:owner,:pool,5,:incumbent,:candidate,'shadow',NOW(6))
            """), {"owner":owner_id,"pool":pool_id,"candidate":version_ids[0],"incumbent":version_ids[1]})
            session.execute(text("""
                INSERT INTO ml_stock_pool_paired_comparison_runs
                  (owner_id,pool_id,horizon_days,candidate_version_id,incumbent_version_id,
                   common_start_date,initial_cash,market_source,signal_adjust_type,
                   nav_adjust_type,execution_fingerprint,idempotency_key,status)
                VALUES (:owner,:pool,5,:candidate,:incumbent,:start,100000,'baostock','qfq',
                        'none',:fingerprint,:key,'preparing')
            """), {"owner":owner_id,"pool":pool_id,"candidate":version_ids[0],
                   "incumbent":version_ids[1],"start":trade_date,"fingerprint":"b"*64,
                   "key":hashlib.sha256(uuid.uuid4().bytes).hexdigest()})
            run_id=int(session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one())

        empty_digest=model_lifecycle_comparison.paired_order_plan_sha256([])
        begin_barrier = threading.Barrier(2)

        def begin_duplicate_batch():
            with factory.begin() as session:
                begin_barrier.wait(timeout=20)
                return model_lifecycle_comparison.begin_paired_order_batch(
                    session, comparison_run_id=run_id, trade_date=trade_date,
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            begin_results = list(executor.map(lambda _: begin_duplicate_batch(), range(2)))
        assert begin_results == ["preparing", "preparing"]

        stage_barrier = threading.Barrier(2)

        def stage_one_role(role):
            with factory.begin() as session:
                stage_barrier.wait(timeout=20)
                model_lifecycle_comparison.mark_paired_order_batch_side(
                    session, comparison_run_id=run_id, trade_date=trade_date,
                    role=role, order_count=0, orders_sha256=empty_digest,
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(stage_one_role, ("candidate", "incumbent")))
        with factory.begin() as session:
            model_lifecycle_comparison.finalize_paired_order_batch(
                session, comparison_run_id=run_id, trade_date=trade_date,
            )
        with factory.begin() as session:
            assert model_lifecycle_comparison.begin_paired_order_batch(
                session,comparison_run_id=run_id,trade_date=trade_date) == "staged"
            model_lifecycle_comparison.mark_paired_order_batch_side(
                session,comparison_run_id=run_id,trade_date=trade_date,role="candidate",
                order_count=0,orders_sha256=empty_digest)

        execute_barrier = threading.Barrier(2)

        def execute_duplicate_batch():
            with factory.begin() as session:
                execute_barrier.wait(timeout=20)
                return model_lifecycle_comparison.mark_paired_order_batch_executed(
                    session, comparison_run_id=run_id, trade_date=trade_date,
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            execute_results = list(executor.map(lambda _: execute_duplicate_batch(), range(2)))
        assert sorted(execute_results) == [False, True]
        with factory() as session:
            row=session.execute(text("""
                SELECT order_batch_status,candidate_order_count,incumbent_order_count,
                       candidate_orders_sha256,incumbent_orders_sha256
                FROM ml_stock_pool_paired_comparison_runs WHERE id=:run
            """),{"run":run_id}).mappings().one()
        assert row["order_batch_status"] == "executed"
        with factory.begin() as session:
            model_lifecycle_comparison.fail_paired_order_batch(
                session, comparison_run_id=run_id,
            )
        with factory() as session:
            terminal_status = session.execute(text("""
                SELECT order_batch_status FROM ml_stock_pool_paired_comparison_runs
                WHERE id=:run
            """), {"run": run_id}).scalar_one()
        assert terminal_status == "executed"
        assert int(row["candidate_order_count"]) == 0
        assert int(row["incumbent_order_count"]) == 0
        assert row["candidate_orders_sha256"] == empty_digest
        assert row["incumbent_orders_sha256"] == empty_digest
        with factory.begin() as session:
            with pytest.raises(ModelLifecycleError, match="必须晚于上次"):
                model_lifecycle_comparison.begin_paired_order_batch(
                    session, comparison_run_id=run_id, trade_date=trade_date,
                )

        incomplete_date = date(2026, 12, 23)
        with factory.begin() as session:
            assert model_lifecycle_comparison.begin_paired_order_batch(
                session,comparison_run_id=run_id,trade_date=incomplete_date) == "preparing"
            model_lifecycle_comparison.mark_paired_order_batch_side(
                session,comparison_run_id=run_id,trade_date=incomplete_date,role="candidate",
                order_count=0,orders_sha256=empty_digest)
        from ashare.ml import model_lifecycle_execution as lifecycle_execution
        monkeypatch.setattr(lifecycle_execution,"SessionLocal",factory)
        cleanup_calls=[]
        monkeypatch.setattr(
            "ashare.ml.model_lifecycle_monitor._cancel_all_pending_account_orders",
            lambda account_id: cleanup_calls.append(account_id) or {"cancelled":0,"failed":0},
        )
        assert lifecycle_execution._paired_order_batch_ready(
            comparison_run_id=run_id,candidate_account_id="missing-candidate",
            incumbent_account_id="missing-incumbent",trade_date=incomplete_date,
        ) is True
        assert cleanup_calls == ["missing-candidate","missing-incumbent"]
        with factory() as session:
            recovered=session.execute(text("""
                SELECT order_batch_status FROM ml_stock_pool_paired_comparison_runs
                WHERE id=:run
            """),{"run":run_id}).scalar_one()
        assert recovered == "failed"
        with factory.begin() as session:
            with pytest.raises(ModelLifecycleError, match="必须晚于上次"):
                model_lifecycle_comparison.begin_paired_order_batch(
                    session, comparison_run_id=run_id, trade_date=incomplete_date,
                )
        next_batch_date = date(2026, 12, 24)
        with factory.begin() as session:
            assert model_lifecycle_comparison.begin_paired_order_batch(
                session, comparison_run_id=run_id, trade_date=next_batch_date,
            ) == "preparing"
            model_lifecycle_comparison.mark_paired_order_batch_side(
                session, comparison_run_id=run_id, trade_date=next_batch_date,
                role="candidate", order_count=0, orders_sha256=empty_digest,
            )
        with factory.begin() as session:
            model_lifecycle_comparison.mark_paired_order_batch_side(
                session, comparison_run_id=run_id, trade_date=next_batch_date,
                role="incumbent", order_count=0, orders_sha256=empty_digest,
            )
            model_lifecycle_comparison.finalize_paired_order_batch(
                session, comparison_run_id=run_id, trade_date=next_batch_date,
            )

        cleanup_calls.clear()
        assert lifecycle_execution._paired_order_batch_ready(
            comparison_run_id=run_id, candidate_account_id="missing-candidate",
            incumbent_account_id="missing-incumbent", trade_date=next_batch_date,
        ) is True
        assert cleanup_calls == []
        # If the market data has not reached the intended session, leave the
        # staged pair untouched and defer execution.
        assert lifecycle_execution._paired_order_batch_ready(
            comparison_run_id=run_id, candidate_account_id="missing-candidate",
            incumbent_account_id="missing-incumbent", trade_date=date(2026, 12, 23),
        ) is False
        assert cleanup_calls == []
        with factory() as session:
            staged_status = session.execute(text("""
                SELECT order_batch_status FROM ml_stock_pool_paired_comparison_runs
                WHERE id=:run
            """), {"run": run_id}).scalar_one()
        assert staged_status == "staged"

        # Missing the intended trading session must fail closed; it must not
        # replay one side on a later date and contaminate paired NAV evidence.
        assert lifecycle_execution._paired_order_batch_ready(
            comparison_run_id=run_id, candidate_account_id="missing-candidate",
            incumbent_account_id="missing-incumbent", trade_date=date(2026, 12, 25),
        ) is False
        assert cleanup_calls == ["missing-candidate", "missing-incumbent"]
        with factory() as session:
            stale_status = session.execute(text("""
                SELECT order_batch_status FROM ml_stock_pool_paired_comparison_runs
                WHERE id=:run
            """), {"run": run_id}).scalar_one()
        assert stale_status == "failed"
        with factory.begin() as session:
            assert model_lifecycle_comparison.begin_paired_order_batch(
                session, comparison_run_id=run_id, trade_date=date(2026, 12, 25),
            ) == "preparing"
    finally:
        with factory.begin() as session:
            session.execute(text("""
                DELETE FROM ml_stock_pool_paired_comparison_nav
                WHERE comparison_run_id IN (
                  SELECT id FROM ml_stock_pool_paired_comparison_runs
                  WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=5
                )
            """),{"owner":owner_id,"pool":pool_id})
            session.execute(text("""
                DELETE FROM ml_stock_pool_paired_comparison_accounts
                WHERE comparison_run_id IN (
                  SELECT id FROM ml_stock_pool_paired_comparison_runs
                  WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=5
                )
            """),{"owner":owner_id,"pool":pool_id})
            session.execute(text("""
                DELETE FROM ml_stock_pool_paired_comparison_runs
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=5
            """),{"owner":owner_id,"pool":pool_id})
            # Audit rows hold foreign keys to model versions; clear this
            # owner/pool scope before removing the referenced versions.
            session.execute(text("""
                DELETE FROM ml_stock_pool_model_audit
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=5
            """),{"owner":owner_id,"pool":pool_id})
            session.execute(text("DELETE FROM ml_stock_pool_model_lifecycle WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=5"),{"owner":owner_id,"pool":pool_id})
            session.execute(text("DELETE FROM ml_stock_pool_model_versions WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=5"),{"owner":owner_id,"pool":pool_id})
            session.execute(text("DELETE FROM app_users WHERE id=:owner"),{"owner":owner_id})
        engine.dispose()
