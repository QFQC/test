from pathlib import Path
import pytest
from ashare.ml.model_lifecycle import (
    ModelLifecycleError, artifact_sha256, validate_candidate_evaluation,
)

def _evaluation(**overrides):
    value = {
        "evaluation_scope": "walk_forward_oos",
        "data_quality_passed": True,
        "point_in_time_fundamentals": True,
        "fold_count": 4,
        "sharpe_ratio": 1.1,
        "max_drawdown": 0.12,
        "net_return": 0.18,
        "win_rate": 0.56,
        "profit_loss_ratio": 1.4,
        "positive_fold_ratio": 0.75,
        "costs_included": True,
        "pipeline_fingerprint": "a" * 64,
    }
    value.update(overrides)
    return value

def test_candidate_evaluation_accepts_valid_oos_evidence():
    result = validate_candidate_evaluation(_evaluation(), 35)
    assert result["closed_trades"] == 35
    assert result["sharpe_ratio"] == 1.1

@pytest.mark.parametrize("evaluation,trades", [
    (_evaluation(evaluation_scope="in_sample"), 50),
    (_evaluation(data_quality_passed=False), 50),
    (_evaluation(point_in_time_fundamentals=False), 50),
    (_evaluation(fold_count=2), 50),
    (_evaluation(sharpe_ratio=float("nan")), 50),
    (_evaluation(max_drawdown=0.4), 50),
    (_evaluation(costs_included=False), 50),
    (_evaluation(), 29),
])
def test_candidate_evaluation_fails_closed(evaluation, trades):
    with pytest.raises(ModelLifecycleError):
        validate_candidate_evaluation(evaluation, trades)

def test_artifact_hash_is_stable_and_rejects_symlink(tmp_path):
    artifact = tmp_path / "model.json"
    artifact.write_text('{"model":"v1"}', encoding="utf-8")
    first = artifact_sha256(str(artifact))
    assert first == artifact_sha256(str(artifact))
    link = tmp_path / "link.json"
    link.symlink_to(artifact)
    with pytest.raises(ModelLifecycleError):
        artifact_sha256(str(link))


def test_rollback_rejects_idempotency_key_used_by_another_lifecycle_action(monkeypatch):
    from ashare.ml import model_lifecycle

    monkeypatch.setattr(
        model_lifecycle,
        "_prior_action",
        lambda *args: {"action": "promoted", "to_version_id": 7},
    )
    with pytest.raises(ModelLifecycleError, match="幂等键"):
        model_lifecycle.rollback_champion(
            object(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, reason="rollback test",
            idempotency_key="promote:7",
        )


@pytest.mark.parametrize(
    "observation",
    [
        {
            "data_quality_passed": True, "execution_healthy": True,
            "observation_days": 19, "closed_trades": 30,
            "sharpe_ratio": 1.0, "net_return": 0.1,
            "max_drawdown": 0.1, "mark_to_market": True,
            "source": "verified_paper_ledger_and_daily_bars",
        },
        {
            "data_quality_passed": True, "execution_healthy": True,
            "observation_days": 20, "closed_trades": 30,
            "sharpe_ratio": 1.0, "net_return": 0.1,
            "max_drawdown": 0.1, "mark_to_market": False,
            "source": "caller_supplied_metrics",
        },
    ],
)
def test_champion_promotion_requires_verified_twenty_day_nav_evidence(observation, monkeypatch):
    from ashare.ml import model_lifecycle

    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "shadow", "candidate_version_id": 7,
        "champion_version_id": 3, "previous_version_id": 2,
    })
    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    with pytest.raises(ModelLifecycleError):
        model_lifecycle.complete_shadow_rollout(
            object(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, observation=observation,
            expected_candidate_version_id=7,
        )


def test_rollback_does_not_mutate_a_newer_candidate_rollout(monkeypatch):
    from ashare.ml import model_lifecycle
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_runtime.load_champion_model",
        lambda *args, **kwargs: {"artifact_version": "v101"}, raising=False,
    )

    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        model_lifecycle, "_lifecycle",
        lambda *args: {
            "rollout_state": "shadow",
            "candidate_version_id": 202,
            "champion_version_id": 101,
            "previous_version_id": 99,
        },
    )
    result = model_lifecycle.rollback_champion(
        object(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, reason="stale monitor",
        idempotency_key="stale-monitor-101",
        expected_candidate_version_id=101,
    )
    assert result["stale"] is True
    assert result["champion_version_id"] == 101


def test_shadow_start_replay_rejects_candidate_that_has_already_left_shadow(monkeypatch):
    from ashare.ml import model_lifecycle

    monkeypatch.setattr(
        model_lifecycle, "_prior_action",
        lambda *args: {"action": "shadow_started", "to_version_id": 7},
    )
    monkeypatch.setattr(
        model_lifecycle, "_lifecycle",
        lambda *args: {
            "rollout_state": "active",
            "candidate_version_id": None,
            "champion_version_id": 7,
        },
    )
    with pytest.raises(ModelLifecycleError, match="已结束"):
        model_lifecycle.begin_shadow_rollout(
            object(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, candidate_version_id=7,
        )


def test_promotion_does_not_apply_old_candidate_evidence_to_newer_rollout(monkeypatch):
    from ashare.ml import model_lifecycle

    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "shadow",
        "candidate_version_id": 202,
        "champion_version_id": 101,
        "previous_version_id": 99,
    })
    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    result = model_lifecycle.complete_shadow_rollout(
        object(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, observation={},
        expected_candidate_version_id=101,
    )
    assert result["stale"] is True
    assert result["champion_version_id"] == 101


@pytest.mark.parametrize(
    "override",
    [
        {"deployment_params": {}},
        {"deployment_params": {"top_n": 0, "min_probability": 0.5}},
        {"deployment_params": {"top_n": 10, "min_probability": 1.5}},
        {"training_policy": {"frequency": "weekly"}},
        {"training_policy": {
            "frequency": "daily",
            "window_calendar_days": 240,
            "as_of_cutoff": "signal_date_inclusive",
            "future_rows": "forbidden",
        }},
        {"deployment_policy": "last_fold_parameters"},
        {"adjust_type": []},
    ],
)
def test_candidate_registration_rejects_invalid_deployment_or_training_contract(tmp_path, override):
    import json
    from ashare.ml.stock_pool_pipeline import (
        stock_pool_id, stock_pool_pipeline_fingerprint,
    )
    from ashare.ml.model_lifecycle import register_candidate

    pool_id = stock_pool_id(["sh600000"], "owner-1")
    fingerprint = stock_pool_pipeline_fingerprint(
        horizon=5, minimum_samples=1000,
        data_source="baostock", adjust_type="qfq",
    )
    deployment_params = {"top_n": 10, "min_probability": 0.55}
    deployment_policy = "median_of_successful_walk_forward_fold_params"
    evaluation_payload = _evaluation(
        pipeline_fingerprint=fingerprint,
        deployment_params=deployment_params,
        deployment_policy=deployment_policy,
    )
    evaluation = validate_candidate_evaluation(evaluation_payload, 35)
    artifact = {
        "owner_id": "owner-1",
        "stock_pool_id": pool_id,
        "stock_pool": ["sh600000"],
        "horizon": 5,
        "artifact_version": "candidate-v1",
        "minimum_samples": 1000,
        "data_source": "baostock",
        "adjust_type": "qfq",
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
        "deployment_params": deployment_params,
        "deployment_policy": deployment_policy,
        "oos_evaluation": evaluation,
    }
    artifact.update(override)
    path = tmp_path / "candidate.json"
    path.write_text(json.dumps(artifact), encoding="utf-8")

    with pytest.raises(ModelLifecycleError):
        register_candidate(
            object(), owner_id="owner-1", pool_id=pool_id,
            horizon_days=5, model_version="candidate-v1",
            artifact_path=str(path), evaluation=evaluation_payload,
            closed_trades=35,
        )


def test_rollback_replay_does_not_report_obsolete_champion_after_new_rollout(monkeypatch):
    from ashare.ml import model_lifecycle

    monkeypatch.setattr(
        model_lifecycle, "_prior_action",
        lambda *args: {"action": "rollback", "to_version_id": 5},
    )
    monkeypatch.setattr(
        model_lifecycle, "_lifecycle",
        lambda *args: {
            "rollout_state": "shadow",
            "candidate_version_id": 9,
            "champion_version_id": 5,
            "previous_version_id": 3,
        },
    )
    with pytest.raises(ModelLifecycleError, match="后续生命周期操作"):
        model_lifecycle.rollback_champion(
            object(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, reason="replay old rollback",
            idempotency_key="old-rollback",
        )


def test_shadow_candidate_rollback_preserves_current_champion(monkeypatch):
    from unittest.mock import Mock
    from ashare.ml import model_lifecycle
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_runtime.load_champion_model",
        lambda *args, **kwargs: {"artifact_version": "v101"},
        raising=False,
    )

    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "shadow",
        "candidate_version_id": 202,
        "champion_version_id": 101,
        "previous_version_id": 99,
    })
    versions = {
        101: {"state": "champion"},
        202: {"state": "candidate"},
    }
    monkeypatch.setattr(
        model_lifecycle, "_version",
        lambda session, version_id, *args: versions[version_id],
    )
    audit = {}
    monkeypatch.setattr(
        model_lifecycle, "_audit",
        lambda *args: audit.update({
            "action": args[4], "from_id": args[5], "to_id": args[6],
            "snapshot": args[8],
        }),
    )
    session = Mock()
    session.execute.return_value.mappings.return_value.one_or_none.return_value = {
        "rollout_state": "active", "candidate_version_id": None,
        "previous_version_id": 99, "champion_version_id": 101,
    }

    result = model_lifecycle.rollback_champion(
        session, owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, reason="candidate shadow checks failed",
        idempotency_key="shadow-fail:202",
        expected_candidate_version_id=202,
    )

    assert result == {"state": "active", "champion_version_id": 101}
    assert versions[101]["state"] == "champion"
    assert versions[202]["state"] == "candidate"
    statements = [str(call.args[0]) for call in session.execute.call_args_list]
    assert any("SET state='rejected'" in statement for statement in statements)
    assert not any("SET state='rolled_back'" in statement for statement in statements)
    assert any("candidate_version_id=NULL" in statement for statement in statements)
    assert audit["action"] == "rollback"
    assert audit["from_id"] == 202 and audit["to_id"] == 101
    assert '"incumbent_preserved": 101' in audit["snapshot"]


def test_shadow_rollback_without_incumbent_enters_safe_disabled(monkeypatch):
    from unittest.mock import Mock
    from ashare.ml import model_lifecycle

    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "shadow",
        "candidate_version_id": 202,
        "champion_version_id": None,
        "previous_version_id": None,
    })
    monkeypatch.setattr(
        model_lifecycle, "_version",
        lambda session, version_id, *args: {"state": "candidate"},
    )
    monkeypatch.setattr(model_lifecycle, "_audit", lambda *args: None)
    session = Mock()
    session.execute.return_value.mappings.return_value.one_or_none.return_value = {
        "rollout_state": "safe_disabled", "candidate_version_id": None,
        "previous_version_id": None, "champion_version_id": None,
    }

    result = model_lifecycle.rollback_champion(
        session, owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, reason="candidate shadow checks failed",
        idempotency_key="shadow-fail:202",
        expected_candidate_version_id=202,
    )

    assert result == {"state": "safe_disabled", "champion_version_id": None}


def test_shadow_start_rejects_missing_candidate_version(monkeypatch):
    from ashare.ml import model_lifecycle

    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "active",
        "candidate_version_id": None,
        "champion_version_id": 3,
        "previous_version_id": 2,
    })
    monkeypatch.setattr(model_lifecycle, "_version", lambda *args: None)

    from unittest.mock import Mock
    session = Mock()
    with pytest.raises(ModelLifecycleError, match="候选状态无效"):
        model_lifecycle.begin_shadow_rollout(
            session, owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, candidate_version_id=999,
        )


def test_rollback_rejects_missing_incumbent_version_with_domain_error(monkeypatch):
    from ashare.ml import model_lifecycle

    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "shadow",
        "candidate_version_id": 202,
        "champion_version_id": 101,
        "previous_version_id": 99,
    })
    monkeypatch.setattr(model_lifecycle, "_version", lambda *args: None)

    with pytest.raises(ModelLifecycleError, match="当前冠军模型状态异常"):
        model_lifecycle.rollback_champion(
            object(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, reason="missing incumbent",
            idempotency_key="missing-incumbent",
            expected_candidate_version_id=202,
        )



def test_shadow_start_rechecks_idempotency_after_lifecycle_lock(monkeypatch):
    from ashare.ml import model_lifecycle

    calls = iter([
        None,
        {"action": "shadow_started", "to_version_id": 7},
    ])
    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: next(calls))
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "shadow",
        "candidate_version_id": 7,
        "champion_version_id": 3,
    })

    class Session:
        def execute(self, *args, **kwargs):
            return None

    result = model_lifecycle.begin_shadow_rollout(
        Session(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, candidate_version_id=7,
    )

    assert result == {
        "state": "shadow", "candidate_version_id": 7,
        "idempotent_replay": True,
    }


def test_rollback_rechecks_idempotency_after_lifecycle_lock(monkeypatch):
    import json
    from ashare.ml import model_lifecycle
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_runtime.load_champion_model",
        lambda *args, **kwargs: {"artifact_version": "v101"}, raising=False,
    )

    calls = iter([
        None,
        {
            "action": "rollback",
            "to_version_id": 101,
            "snapshot_json": json.dumps({
                "incumbent_preserved": 101,
                "previous_version_preserved": 99,
            }),
        },
    ])
    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: next(calls))
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "active",
        "candidate_version_id": None,
        "champion_version_id": 101,
        "previous_version_id": 99,
    })
    from unittest.mock import Mock
    session = Mock()
    session.execute.return_value.mappings.return_value.one_or_none.return_value = {
        "champion_version_id": 101,
        "previous_version_id": 99,
        "candidate_version_id": None,
        "rollout_state": "active",
    }
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_runtime.load_champion_model",
        lambda *_args, **_kwargs: {"artifact_version": "v101"},
    )

    result = model_lifecycle.rollback_champion(
        session, owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, reason="concurrent replay",
        idempotency_key="same-rollback",
    )

    assert result == {
        "state": "active", "champion_version_id": 101,
        "idempotent_replay": True,
    }
    session.execute.assert_called_once()
    statement = str(session.execute.call_args.args[0])
    assert "SELECT champion_version_id,previous_version_id,candidate_version_id,rollout_state" in statement
    assert statement.lstrip().upper().startswith("SELECT ")
    assert "FOR UPDATE" in statement.upper()


def test_prior_action_current_read_uses_locking_read():
    from ashare.ml import model_lifecycle

    class Result:
        def mappings(self):
            return self

        def one_or_none(self):
            return None

    class Session:
        def execute(self, statement, params):
            self.sql = str(statement)
            self.params = params
            return Result()

    session = Session()
    model_lifecycle._prior_action(
        session, owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, key="same-action", current_read=True,
    )

    assert "FOR UPDATE" in session.sql
    assert session.params["owner"] == "owner-1"
    assert len(session.params["key"]) == 64


def test_active_champion_rollback_rejects_stale_champion_pointer(monkeypatch):
    import ashare.ml.model_lifecycle as lifecycle

    monkeypatch.setattr(lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(lifecycle, "_lifecycle", lambda *args, **kwargs: {
        "rollout_state": "active",
        "champion_version_id": 22,
        "previous_version_id": 11,
    })
    result = lifecycle.rollback_champion(
        object(), owner_id="owner", pool_id="a" * 16, horizon_days=5,
        reason="stale active champion", idempotency_key="stale-active-rollback",
        expected_champion_version_id=21,
    )
    assert result == {
        "state": "active", "stale": True, "champion_version_id": 22,
    }


def test_complete_champion_observation_fails_closed_without_twenty_nav_days():
    import ashare.ml.model_lifecycle as lifecycle

    with pytest.raises(lifecycle.ModelLifecycleError, match="不得少于 20"):
        lifecycle.complete_champion_observation(
            object(), owner_id="owner", pool_id="a" * 16, horizon_days=5,
            expected_champion_version_id=22, expected_previous_version_id=11,
            observation={
                "data_quality_passed": True, "execution_healthy": True,
                "mark_to_market": True,
                "source": "verified_paper_ledger_and_daily_bars",
                "observation_days": 19, "closed_trades": 30,
                "net_return": 0.1, "sharpe_ratio": 1.0, "max_drawdown": 0.1,
                "paired_comparison": {
                    "comparison_run_id": 44,
                    "candidate_version_id": 22,
                    "incumbent_version_id": 11,
                    "relative_gate": {
                        "passed": True, "status": "passed",
                        "comparison_policy": "zero_tolerance_non_regression",
                        "observation_days": 20,
                        "checks": {
                            "net_return": True, "sharpe_ratio": True,
                            "max_drawdown": True,
                        },
                    },
                    "candidate_metrics": {
                        "net_return": 0.12, "sharpe_ratio": 1.2, "max_drawdown": 0.1,
                    },
                    "incumbent_metrics": {
                        "net_return": 0.10, "sharpe_ratio": 1.0, "max_drawdown": 0.12,
                    },
                },
            },
        )


def test_first_champion_observation_can_complete_without_previous_version(monkeypatch):
    import ashare.ml.model_lifecycle as lifecycle

    state = {
        "rollout_state": "active",
        "champion_version_id": 22,
        "previous_version_id": None,
    }
    monkeypatch.setattr(lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(lifecycle, "_lifecycle", lambda *args, **kwargs: state)
    monkeypatch.setattr(
        lifecycle, "_version",
        lambda *args, **kwargs: {"state": "champion"},
    )
    audited = []
    monkeypatch.setattr(lifecycle, "_audit", lambda *args, **kwargs: audited.append(kwargs))
    class Result:
        rowcount = 1
        def mappings(self):
            return self
        def one_or_none(self):
            return {
                "rollout_state": "safe_disabled", "candidate_version_id": None,
                "previous_version_id": None, "champion_version_id": None,
            }
    class Session:
        def execute(self, *args, **kwargs):
            return Result()

    result = lifecycle.complete_champion_observation(
        Session(), owner_id="owner", pool_id="c" * 16, horizon_days=5,
        expected_champion_version_id=22, expected_previous_version_id=None,
        observation={
            "data_quality_passed": True, "execution_healthy": True,
            "mark_to_market": True,
            "source": "verified_paper_ledger_and_daily_bars",
            "observation_days": 20, "closed_trades": 30,
            "net_return": 0.1, "sharpe_ratio": 1.0, "max_drawdown": 0.1,
        },
    )

    assert result == {"state": "active", "champion_version_id": 22}
    assert len(audited) == 1


def test_first_champion_active_rollback_enters_safe_disabled(monkeypatch):
    import ashare.ml.model_lifecycle as lifecycle

    state = {
        "rollout_state": "active",
        "champion_version_id": 22,
        "previous_version_id": None,
    }
    monkeypatch.setattr(lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(lifecycle, "_lifecycle", lambda *args, **kwargs: state)
    monkeypatch.setattr(
        lifecycle, "_version",
        lambda *args, **kwargs: {"state": "champion"},
    )
    monkeypatch.setattr(lifecycle, "_audit", lambda *args, **kwargs: None)
    class Result:
        rowcount = 1
        def mappings(self):
            return self
        def one_or_none(self):
            return {
                "rollout_state": "safe_disabled",
                "champion_version_id": None,
                "previous_version_id": None,
                "candidate_version_id": None,
            }
    class Session:
        def execute(self, *args, **kwargs):
            return Result()

    result = lifecycle.rollback_champion(
        Session(), owner_id="owner", pool_id="d" * 16, horizon_days=5,
        reason="first champion failed post-promotion observation",
        idempotency_key="first-champion-post-promotion-rollback",
        expected_champion_version_id=22,
    )

    assert result == {"state": "safe_disabled", "champion_version_id": None}


def test_shadow_promotion_with_incumbent_requires_passed_paired_comparison():
    from ashare.ml import model_lifecycle

    state = {
        "rollout_state": "shadow", "candidate_version_id": 7,
        "champion_version_id": 3, "previous_version_id": 2,
    }
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: state)
    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    observation = {
        "data_quality_passed": True, "execution_healthy": True,
        "observation_days": 20, "closed_trades": 30,
        "sharpe_ratio": 1.0, "net_return": 0.1,
        "max_drawdown": 0.1, "mark_to_market": True,
        "source": "verified_paper_ledger_and_daily_bars",
    }
    try:
        with pytest.raises(ModelLifecycleError, match="同期 paired comparison"):
            model_lifecycle.complete_shadow_rollout(
                object(), owner_id="owner-1", pool_id="a" * 16,
                horizon_days=5, observation=observation,
                expected_candidate_version_id=7,
            )
    finally:
        monkeypatch.undo()


def test_post_promotion_observation_with_previous_champion_requires_paired_gate():
    from ashare.ml import model_lifecycle

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: {
        "rollout_state": "active", "candidate_version_id": None,
        "champion_version_id": 7, "previous_version_id": 3,
    })
    observation = {
        "data_quality_passed": True, "execution_healthy": True,
        "mark_to_market": True, "source": "verified_paper_ledger_and_daily_bars",
        "observation_days": 20, "closed_trades": 30,
        "net_return": 0.1, "sharpe_ratio": 1.0, "max_drawdown": 0.1,
    }
    try:
        with pytest.raises(ModelLifecycleError, match="同期 paired comparison"):
            model_lifecycle.complete_champion_observation(
                object(), owner_id="owner-1", pool_id="a" * 16,
                horizon_days=5, expected_champion_version_id=7,
                expected_previous_version_id=3, observation=observation,
            )
    finally:
        monkeypatch.undo()


def test_paired_promotion_evidence_guard_recomputes_zero_tolerance_metrics():
    from ashare.ml import model_lifecycle

    observation = {
        "paired_comparison": {
            "comparison_run_id": 44,
            "candidate_version_id": 201,
            "incumbent_version_id": 199,
            "relative_gate": {
                "passed": True,
                "status": "passed",
                "comparison_policy": "zero_tolerance_non_regression",
                "observation_days": 20,
                "checks": {
                    "net_return": True,
                    "sharpe_ratio": True,
                    "max_drawdown": True,
                },
            },
            "candidate_metrics": {
                "net_return": 0.12, "sharpe_ratio": 1.2, "max_drawdown": 0.10,
            },
            "incumbent_metrics": {
                "net_return": 0.10, "sharpe_ratio": 1.0, "max_drawdown": 0.12,
            },
        },
    }
    model_lifecycle._validate_paired_comparison_payload(
        observation, candidate_version_id=201, incumbent_version_id=199,
    )


def test_paired_promotion_evidence_guard_rejects_forged_pass_flag():
    from ashare.ml import model_lifecycle

    observation = {
        "paired_comparison": {
            "comparison_run_id": 44,
            "candidate_version_id": 201,
            "incumbent_version_id": 199,
            "relative_gate": {
                "passed": True,
                "status": "passed",
                "comparison_policy": "zero_tolerance_non_regression",
                "observation_days": 20,
                "checks": {
                    "net_return": True,
                    "sharpe_ratio": True,
                    "max_drawdown": True,
                },
            },
            "candidate_metrics": {
                "net_return": 0.12, "sharpe_ratio": 0.9, "max_drawdown": 0.10,
            },
            "incumbent_metrics": {
                "net_return": 0.10, "sharpe_ratio": 1.0, "max_drawdown": 0.12,
            },
        },
    }
    with pytest.raises(model_lifecycle.ModelLifecycleError, match="指标与零容忍"):
        model_lifecycle._validate_paired_comparison_payload(
            observation, candidate_version_id=201, incumbent_version_id=199,
        )


def test_paired_promotion_evidence_guard_rejects_boolean_version_identity():
    from ashare.ml import model_lifecycle

    observation = {
        "paired_comparison": {
            "comparison_run_id": 44,
            "candidate_version_id": True,
            "incumbent_version_id": 199,
            "relative_gate": {
                "passed": True, "status": "passed",
                "comparison_policy": "zero_tolerance_non_regression",
                "observation_days": 20,
                "checks": {
                    "net_return": True, "sharpe_ratio": True, "max_drawdown": True,
                },
            },
            "candidate_metrics": {
                "net_return": 0.12, "sharpe_ratio": 1.2, "max_drawdown": 0.10,
            },
            "incumbent_metrics": {
                "net_return": 0.10, "sharpe_ratio": 1.0, "max_drawdown": 0.12,
            },
        },
    }
    with pytest.raises(model_lifecycle.ModelLifecycleError, match="版本与生命周期指针"):
        model_lifecycle._validate_paired_comparison_payload(
            observation, candidate_version_id=1, incumbent_version_id=199,
        )


def test_lifecycle_boundary_reloads_paired_gate_from_mysql_not_caller_flag(monkeypatch):
    from ashare.ml import model_lifecycle, model_lifecycle_comparison

    state = {
        "rollout_state": "shadow", "candidate_version_id": 201,
        "champion_version_id": 199, "previous_version_id": None,
    }
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: state)
    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)

    class Result:
        def mappings(self): return self
        def one_or_none(self):
            return {
                "id": 44, "candidate_version_id": 201,
                "incumbent_version_id": 199, "status": "running",
            }

    class Session:
        def execute(self, *args, **kwargs): return Result()

    caller_claim = {
        "data_quality_passed": True, "execution_healthy": True,
        "observation_days": 20, "closed_trades": 30,
        "sharpe_ratio": 1.0, "net_return": 0.1,
        "max_drawdown": 0.1, "mark_to_market": True,
        "source": "verified_paper_ledger_and_daily_bars",
        "paired_comparison": {
            "comparison_run_id": 44,
            "through_trade_date": "2026-12-21",
            "candidate_version_id": 201,
            "incumbent_version_id": 199,
            "relative_gate": {
                "passed": True, "status": "passed",
                "comparison_policy": "zero_tolerance_non_regression",
                "observation_days": 20,
                "checks": {
                    "net_return": True, "sharpe_ratio": True, "max_drawdown": True,
                },
            },
            "candidate_metrics": {
                "net_return": 0.12, "sharpe_ratio": 1.3, "max_drawdown": 0.10,
            },
            "incumbent_metrics": {
                "net_return": 0.10, "sharpe_ratio": 1.2, "max_drawdown": 0.12,
            },
        },
    }
    monkeypatch.setattr(
        model_lifecycle_comparison, "load_paired_comparison_metrics",
        lambda *args, **kwargs: {
            "relative_gate": {
                "passed": False, "status": "regressed",
                "comparison_policy": "zero_tolerance_non_regression",
                "observation_days": 20,
                "regressions": ["sharpe_ratio"],
                "checks": {
                    "net_return": True, "sharpe_ratio": False, "max_drawdown": True,
                },
            },
            "candidate_metrics": {
                "net_return": 0.12, "sharpe_ratio": 0.9, "max_drawdown": 0.10,
            },
            "incumbent_metrics": {
                "net_return": 0.10, "sharpe_ratio": 1.2, "max_drawdown": 0.12,
            },
        },
    )
    with pytest.raises(ModelLifecycleError, match="相对非退化门禁未通过"):
        model_lifecycle.complete_shadow_rollout(
            Session(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, observation=caller_claim,
            expected_candidate_version_id=201,
        )


def test_lifecycle_boundary_rejects_paired_run_identity_mismatch(monkeypatch):
    from ashare.ml import model_lifecycle

    state = {
        "rollout_state": "shadow", "candidate_version_id": 201,
        "champion_version_id": 199, "previous_version_id": None,
    }
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args: state)
    monkeypatch.setattr(model_lifecycle, "_prior_action", lambda *args, **kwargs: None)

    class Result:
        def mappings(self): return self
        def one_or_none(self): return None

    class Session:
        def execute(self, *args, **kwargs): return Result()

    observation = {
        "paired_comparison": {
            "comparison_run_id": 44,
            "through_trade_date": "2026-12-21",
        },
    }
    with pytest.raises(ModelLifecycleError, match="MySQL run 与当前生命周期身份"):
        model_lifecycle.complete_shadow_rollout(
            Session(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, observation=observation,
            expected_candidate_version_id=201,
        )


@pytest.mark.parametrize("lifecycle_state", ["shadow", "active"])
def test_paired_evidence_reload_binds_live_lifecycle_and_candidate_rollout_account(monkeypatch, lifecycle_state):
    from ashare.ml import model_lifecycle, model_lifecycle_comparison

    class Result:
        def mappings(self): return self
        def one_or_none(self):
            return {
                "id": 44, "candidate_version_id": 201,
                "incumbent_version_id": 199, "status": "running",
            }

    class Session:
        def __init__(self): self.statement = ""; self.params = {}
        def execute(self, statement, params=None):
            self.statement = str(statement)
            self.params = params or {}
            return Result()

    metrics = {
        "relative_gate": {
            "passed": True, "status": "passed",
            "comparison_policy": "zero_tolerance_non_regression",
            "observation_days": 20,
            "checks": {"net_return": True, "sharpe_ratio": True, "max_drawdown": True},
        },
        "candidate_metrics": {"net_return": 0.12, "sharpe_ratio": 1.2, "max_drawdown": 0.10},
        "incumbent_metrics": {"net_return": 0.10, "sharpe_ratio": 1.0, "max_drawdown": 0.12},
    }
    monkeypatch.setattr(
        model_lifecycle_comparison, "load_paired_comparison_metrics",
        lambda *args, **kwargs: metrics,
    )
    session = Session()
    verified = model_lifecycle._require_paired_comparison_evidence(
        session,
        {"paired_comparison": {
            "comparison_run_id": 44,
            "through_trade_date": "2026-12-21",
        }},
        owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
        candidate_version_id=201, incumbent_version_id=199,
        lifecycle_state=lifecycle_state,
    )
    assert verified["relative_gate"]["passed"] is True
    assert "JOIN ml_stock_pool_model_lifecycle" in session.statement
    assert "JOIN ml_stock_pool_rollout_accounts" in session.statement
    assert "b.account_id=c.account_id" in session.statement
    assert ":lifecycle_state='shadow'" in session.statement
    assert ":lifecycle_state='active'" in session.statement
    assert session.params["lifecycle_state"] == lifecycle_state


def test_post_promotion_observation_idempotent_replay_does_not_reopen_pair_run(monkeypatch):
    from ashare.ml import model_lifecycle

    state = {
        "rollout_state": "active",
        "champion_version_id": 7,
        "previous_version_id": None,
    }
    monkeypatch.setattr(
        model_lifecycle, "_prior_action",
        lambda *args, **kwargs: {
            "action": "promotion_observation_done", "to_version_id": 7,
        },
    )
    monkeypatch.setattr(model_lifecycle, "_lifecycle", lambda *args, **kwargs: state)
    observation = {
        "data_quality_passed": True, "execution_healthy": True,
        "mark_to_market": True, "source": "verified_paper_ledger_and_daily_bars",
        "observation_days": 20, "closed_trades": 30,
        "net_return": 0.1, "sharpe_ratio": 1.0, "max_drawdown": 0.1,
    }
    result = model_lifecycle.complete_champion_observation(
        object(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, expected_champion_version_id=7,
        expected_previous_version_id=3, observation=observation,
    )
    assert result == {
        "state": "active", "champion_version_id": 7,
        "idempotent_replay": True,
    }


def test_missing_candidate_rollback_does_not_reject_a_newer_candidate(monkeypatch):
    import ashare.ml.model_lifecycle as lifecycle

    monkeypatch.setattr(lifecycle, "_prior_action", lambda *args, **kwargs: None)
    monkeypatch.setattr(lifecycle, "_lifecycle", lambda *args, **kwargs: {
        "rollout_state": "shadow",
        "candidate_version_id": 88,
        "champion_version_id": 22,
        "previous_version_id": 11,
    })
    result = lifecycle.rollback_champion(
        object(), owner_id="owner", pool_id="e" * 16, horizon_days=5,
        reason="stale monitor observed missing candidate",
        idempotency_key="missing-candidate-stale-monitor",
        expected_candidate_version_id=-1,
    )
    assert result == {
        "state": "shadow", "stale": True, "champion_version_id": 22,
    }


def test_rollback_postconditions_require_restored_champion_artifact(monkeypatch):
    from ashare.ml import model_lifecycle

    class Result:
        def mappings(self):
            return self
        def one_or_none(self):
            return {
                "champion_version_id": 41,
                "previous_version_id": None,
                "candidate_version_id": None,
                "rollout_state": "rolled_back",
            }

    class Session:
        def execute(self, *_args, **_kwargs):
            return Result()

    loaded = []
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_runtime.load_champion_model",
        lambda session, **kwargs: loaded.append(kwargs) or {"artifact_version": "v41"},
    )
    model_lifecycle._assert_rollback_postconditions(
        Session(), owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
        expected_state="rolled_back", expected_champion_version_id=41,
    )
    assert loaded == [{
        "owner_id": "owner-1", "pool_id": "a" * 16, "horizon_days": 5,
    }]


def test_rollback_postconditions_fail_closed_when_restored_artifact_unavailable(monkeypatch):
    from ashare.ml import model_lifecycle

    class Result:
        def mappings(self):
            return self
        def one_or_none(self):
            return {
                "champion_version_id": 41,
                "previous_version_id": None,
                "candidate_version_id": None,
                "rollout_state": "rolled_back",
            }

    class Session:
        def execute(self, *_args, **_kwargs):
            return Result()

    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_runtime.load_champion_model",
        lambda *_args, **_kwargs: None,
    )
    with pytest.raises(ModelLifecycleError, match="无法加载"):
        model_lifecycle._assert_rollback_postconditions(
            Session(), owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
            expected_state="rolled_back", expected_champion_version_id=41,
        )


def test_rollback_postconditions_reject_candidate_left_in_shadow():
    from ashare.ml import model_lifecycle

    class Result:
        def mappings(self):
            return self
        def one_or_none(self):
            return {
                "champion_version_id": 41,
                "previous_version_id": None,
                "candidate_version_id": 42,
                "rollout_state": "rolled_back",
            }

    class Session:
        def execute(self, *_args, **_kwargs):
            return Result()

    with pytest.raises(ModelLifecycleError, match="状态校验失败"):
        model_lifecycle._assert_rollback_postconditions(
            Session(), owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
            expected_state="rolled_back", expected_champion_version_id=41,
        )


def test_rollback_postconditions_reject_previous_champion_pointer_drift():
    from ashare.ml import model_lifecycle

    class Result:
        def mappings(self):
            return self
        def one_or_none(self):
            return {
                "champion_version_id": 41,
                "previous_version_id": 99,
                "candidate_version_id": None,
                "rollout_state": "active",
            }

    class Session:
        def execute(self, *_args, **_kwargs):
            return Result()

    with pytest.raises(ModelLifecycleError, match="状态校验失败"):
        model_lifecycle._assert_rollback_postconditions(
            Session(), owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
            expected_state="active", expected_champion_version_id=41,
            expected_previous_version_id=42,
        )
