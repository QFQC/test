import pytest
from datetime import date

from ashare.ml.model_lifecycle_monitor import assess_rollout_execution


def test_rollout_execution_requires_active_bound_account():
    healthy, reason = assess_rollout_execution(
        account_status=None, order_count=0, rejected_count=0,
        fill_count=0, invalid_fee_count=0,
    )
    assert not healthy
    assert "账户" in reason


def test_rollout_execution_rejects_high_order_rejection_rate():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=20, rejected_count=6,
        fill_count=14, invalid_fee_count=0,
    )
    assert not healthy
    assert "拒绝率" in reason


def test_rollout_execution_rejects_invalid_fill_fees():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=12, rejected_count=0,
        fill_count=12, invalid_fee_count=1,
    )
    assert not healthy
    assert "费用" in reason


def test_rollout_execution_does_not_infer_profitability_from_fills():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=12, rejected_count=1,
        fill_count=11, invalid_fee_count=0,
    )
    assert healthy
    assert "完整性" in reason


def test_rollout_execution_rejects_unattributed_orders():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=4, rejected_count=0,
        fill_count=3, invalid_fee_count=0, unattributed_order_count=1,
    )
    assert not healthy
    assert "未标记" in reason


def test_rollout_execution_rejects_cash_flows_that_distort_nav():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=4, rejected_count=0,
        fill_count=3, invalid_fee_count=0, cash_movement_count=1,
    )
    assert not healthy
    assert "资金存取" in reason


def test_rollout_account_binding_is_scoped_to_each_candidate_version(monkeypatch):
    from contextlib import nullcontext
    from ashare.ml import model_lifecycle_monitor as monitor
    class Result:
        def __init__(self, value=None):
            self.value = value
        def first(self):
            return self.value
        def mappings(self):
            return self
        def one_or_none(self):
            return self.value
        def one(self):
            return self.value
        def scalar_one_or_none(self):
            return self.value

    inserted = []
    class Session:
        def __init__(self, candidate_id, account_use=None, last_execution_date=None, cash_movements=0):
            self.candidate_id = candidate_id
            self.account_use = account_use
            self.last_execution_date = last_execution_date
            self.cash_movements = cash_movements
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext()
        def execute(self, statement, params=None):
            sql = str(statement)
            params = params or {}
            if "FROM app_user_paper_accounts" in sql:
                return Result({
                    "status": "active",
                    "last_execution_date": self.last_execution_date,
                    "initial_cash": "100000",
                    "cash_balance": "100000",
                    "reserved_cash": "0",
                })
            if "FROM ml_stock_pool_model_lifecycle" in sql and "SELECT candidate_version_id" in sql:
                return Result({"candidate_version_id": self.candidate_id})
            if "SELECT account_id FROM ml_stock_pool_rollout_accounts" in sql:
                return Result(None)
            if "SELECT id FROM ml_stock_pool_rollout_accounts" in sql and "WHERE account_id=:account" in sql:
                return Result(self.account_use)
            if "FROM paper_orders WHERE account_id" in sql and "AS orders" in sql:
                return Result({
                    "orders": 0, "fills": 0, "positions": 0,
                    "cash_movements": self.cash_movements,
                    "opening_ledger_count": 1,
                })
            if "FROM ml_stock_pool_model_versions" in sql:
                return Result({"artifact_path": "/immutable/model.json", "artifact_sha256": "a" * 64})
            if "INSERT INTO ml_stock_pool_rollout_accounts" in sql:
                inserted.append(dict(params))
                return Result()
            return Result()

    sessions = iter([
        Session(101), Session(102),
        Session(103, account_use={"id": 99, "candidate_version_id": 101}),
    ])
    monkeypatch.setattr(monitor, "SessionLocal", lambda: next(sessions))
    monkeypatch.setattr(
        "ashare.ml.artifact_store.load_model_artifact",
        lambda *args: {"data_source": "baostock", "adjust_type": "qfq"},
    )

    monitor.bind_rollout_account(
        owner_id="owner-1", pool_id="a" * 16, horizon_days=5, account_id="paper-a",
    )
    monitor.bind_rollout_account(
        owner_id="owner-1", pool_id="a" * 16, horizon_days=5, account_id="paper-b",
    )
    with pytest.raises(ValueError, match="已用于其他候选版本"):
        monitor.bind_rollout_account(
            owner_id="owner-1", pool_id="a" * 16, horizon_days=5, account_id="paper-a",
        )

    assert [item["candidate"] for item in inserted] == [101, 102]
    assert [item["account"] for item in inserted] == ["paper-a", "paper-b"]

    monkeypatch.setattr(
        monitor, "SessionLocal",
        lambda: Session(104, last_execution_date=date(2026, 12, 18)),
    )
    with pytest.raises(ValueError, match="从未执行过"):
        monitor.bind_rollout_account(
            owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
            account_id="paper-previously-executed",
        )


def test_rollout_end_cancels_pending_candidate_orders(monkeypatch):
    from ashare.ml import model_lifecycle_monitor as monitor
    from ashare.paper_trading import service

    class Result:
        def __init__(self, rows=None, mapping=None):
            self.rows = rows or []
            self.mapping = mapping
        def scalars(self): return self
        def all(self): return self.rows
        def mappings(self): return self
        def one_or_none(self): return self.mapping

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params):
            sql = str(statement)
            if "FROM ml_stock_pool_paired_comparison_accounts" in sql:
                return Result(mapping=None)
            assert params == {
                "account": "paper-1", "tag": "stock-pool-model:123;%",
            }
            return Result(rows=["order-1", "order-2"])

    cancelled = []
    monkeypatch.setattr(monitor, "SessionLocal", lambda: Session())
    monkeypatch.setattr(
        service, "cancel_order",
        lambda order_id: cancelled.append(order_id) or {"status": "cancelled"},
    )
    result = monitor._cancel_candidate_pending_orders(
        account_id="paper-1", candidate_version_id=123,
    )
    assert cancelled == ["order-1", "order-2"]
    assert result == {"cancelled": 2, "failed": 0}



def test_ended_rollout_order_cancellation_is_retried(monkeypatch):
    from ashare.ml import model_lifecycle_monitor as monitor

    class Result:
        def mappings(self):
            return self
        def all(self):
            return [
                {"account_id": "paper-1", "candidate_version_id": 123},
                {"account_id": "paper-2", "candidate_version_id": 456},
                {"account_id": "paper-legacy", "candidate_version_id": None},
            ]

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement):
            sql = str(statement)
            if "ml_stock_pool_paired_comparison_accounts" in sql:
                class Empty:
                    def scalars(self): return self
                    def all(self): return []
                return Empty()
            assert "rollout_state='shadow'" in sql
            assert "promotion_observation_done" in sql
            assert "EXISTS" in sql
            return Result()

    attempts = []
    responses = iter([
        {"cancelled": 1, "failed": 1},
        {"cancelled": 2, "failed": 0},
        {"cancelled": 3, "failed": 0},
    ])
    monkeypatch.setattr(monitor, "SessionLocal", lambda: Session())
    monkeypatch.setattr(
        monitor, "_cancel_all_pending_account_orders",
        lambda account_id: attempts.append(account_id) or next(responses),
    )

    result = monitor._cancel_ended_rollout_pending_orders()

    assert attempts == ["paper-1", "paper-2", "paper-legacy"]
    assert result == {"cancelled": 6, "failed": 1}

def test_pending_order_cleanup_counts_non_cancelled_results_as_failures(monkeypatch):
    from ashare.ml import model_lifecycle_monitor as monitor
    from ashare.paper_trading import service

    class Result:
        def scalars(self):
            return self
        def all(self):
            return ["order-1"]
        def mappings(self):
            return self
        def one_or_none(self):
            return None

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params):
            return Result()

    monkeypatch.setattr(monitor, "SessionLocal", lambda: Session())
    monkeypatch.setattr(
        service, "cancel_order", lambda order_id: {"status": "filled"},
    )
    result = monitor._cancel_candidate_pending_orders(
        account_id="paper-1", candidate_version_id=123,
    )
    assert result == {"cancelled": 0, "failed": 1}


def test_rollout_execution_rejects_failed_paper_account_reconciliation():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=12, rejected_count=0,
        fill_count=12, invalid_fee_count=0, reconciliation_failed=1,
    )
    assert not healthy
    assert "对账失败" in reason


@pytest.mark.parametrize("field,value", [
    ("order_count", True),
    ("rejected_count", False),
    ("fill_count", 1.5),
    ("invalid_fee_count", -1),
    ("unattributed_order_count", "1"),
    ("cash_movement_count", True),
    ("reconciliation_failed", -1),
    ("stale_pre_promotion_fill_count", -1),
    ("stale_pre_promotion_fill_count", True),
    ("stale_pre_promotion_pending_count", -1),
    ("stale_pre_promotion_pending_count", True),
])
def test_rollout_execution_rejects_invalid_monitor_counter_types_and_values(field, value):
    counters = {
        "order_count": 12,
        "rejected_count": 1,
        "fill_count": 11,
        "invalid_fee_count": 0,
        "unattributed_order_count": 0,
        "cash_movement_count": 0,
        "reconciliation_failed": 0,
        "stale_pre_promotion_fill_count": 0,
        "stale_pre_promotion_pending_count": 0,
    }
    counters[field] = value
    healthy, reason = assess_rollout_execution(
        account_status="active", **counters,
    )
    assert not healthy
    assert "数据无效" in reason


def test_rollout_execution_rejects_rejected_count_above_total_orders():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=2, rejected_count=3,
        fill_count=0, invalid_fee_count=0,
    )
    assert not healthy
    assert "超过订单总数" in reason


def test_rollout_execution_rejects_fills_without_any_rollout_orders():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=0, rejected_count=0,
        fill_count=1, invalid_fee_count=0,
    )
    assert not healthy
    assert "成交记录" in reason


def test_rollout_execution_rejects_fills_when_all_orders_were_rejected():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=3, rejected_count=3,
        fill_count=1, invalid_fee_count=0,
    )
    assert not healthy
    assert "全部订单均被拒绝" in reason


def test_monitor_rollouts_does_not_rollback_a_newer_candidate_from_stale_snapshot(monkeypatch):
    from datetime import datetime, timedelta
    from unittest.mock import Mock
    from ashare.ml import model_lifecycle_monitor as monitor

    now = datetime(2026, 12, 21, 21, 0, 0)
    rollout = {
        "owner_id": "owner-1",
        "pool_id": "a" * 16,
        "horizon_days": 5,
        "candidate_version_id": 7,
        "rollout_started_at": now - timedelta(days=1),
        "account_id": None,
        "market_source": "baostock",
        "adjust_type": "qfq",
        "account_status": None,
    }

    class Result:
        def __init__(self, rows=None, scalar=None):
            self.rows = rows or []
            self.scalar = scalar

        def mappings(self):
            return self

        def all(self):
            return self.rows

        def scalar_one_or_none(self):
            return self.scalar

    class Session:
        def __init__(self):
            self.commits = 0
            self.closed = False
            self.lock_reads = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()
            return False

        def execute(self, statement, params=None):
            sql = str(statement)
            if "SELECT l.owner_id" in sql:
                return Result(rows=[rollout])
            if "SELECT candidate_version_id FROM ml_stock_pool_model_lifecycle" in sql:
                self.lock_reads += 1
                return Result(scalar=8)
            raise AssertionError(f"unexpected monitor query: {sql}")

        def commit(self):
            self.commits += 1

        def close(self):
            self.closed = True

    session = Session()
    rollback = Mock()
    monkeypatch.setattr(monitor, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        "ashare.paper_trading.service.reconcile_paper_account",
        lambda account_id: {"promotion_eligible": True}, raising=False,
    )
    monkeypatch.setattr(monitor, "now_shanghai_naive", lambda: now)
    monkeypatch.setattr(
        monitor, "_cancel_ended_rollout_pending_orders",
        lambda: {"cancelled": 0, "failed": 0},
    )
    monkeypatch.setattr(monitor, "rollback_champion", rollback)
    monkeypatch.setattr(
        monitor, "monitor_promoted_champions",
        lambda: {"completed": 0, "rolled_back": 0, "cancelled_orders": 0, "cancellation_failures": 0},
    )

    result = monitor.monitor_model_rollouts()

    assert result == {
        "monitored": 1, "rolled_back": 0, "promoted": 0,
        "cancelled_orders": 0, "cancellation_failures": 0,
        "promotion_observations_completed": 0, "promotion_rolled_back": 0,
    }
    assert session.lock_reads == 1
    assert session.commits == 1
    assert session.closed
    rollback.assert_not_called()


def test_monitor_rollouts_fails_closed_when_shadow_account_binding_never_arrives(monkeypatch):
    from datetime import datetime, timedelta
    from unittest.mock import Mock
    from ashare.ml import model_lifecycle_monitor as monitor

    now = datetime(2026, 12, 21, 21, 0, 0)
    rollout = {
        "owner_id": "owner-2",
        "pool_id": "b" * 16,
        "horizon_days": 10,
        "candidate_version_id": 42,
        "champion_version_id": None,
        "rollout_started_at": now - timedelta(hours=25),
        "account_id": None,
        "market_source": "baostock",
        "adjust_type": "qfq",
        "account_status": None,
    }

    class Result:
        def __init__(self, rows=None, scalar=None):
            self.rows = rows or []
            self.scalar = scalar

        def mappings(self):
            return self

        def all(self):
            return self.rows

        def scalar_one_or_none(self):
            return self.scalar

    class Session:
        def __init__(self):
            self.commits = 0
            self.closed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()
            return False

        def execute(self, statement, params=None):
            sql = str(statement)
            if "SELECT l.owner_id" in sql:
                return Result(rows=[rollout])
            if "SELECT candidate_version_id FROM ml_stock_pool_model_lifecycle" in sql:
                assert "FOR UPDATE" in sql
                return Result(scalar=42)
            raise AssertionError(f"unexpected monitor query: {sql}")

        def commit(self):
            self.commits += 1

        def close(self):
            self.closed = True

    session = Session()
    rollback = Mock(return_value={"state": "active", "champion_version_id": 9})
    cancel = Mock(return_value={"cancelled": 0, "failed": 0})
    monkeypatch.setattr(monitor, "SessionLocal", lambda: session)
    monkeypatch.setattr(monitor, "now_shanghai_naive", lambda: now)
    monkeypatch.setattr(
        monitor, "_cancel_ended_rollout_pending_orders",
        lambda: {"cancelled": 0, "failed": 0},
    )
    monkeypatch.setattr(monitor, "rollback_champion", rollback)
    monkeypatch.setattr(monitor, "_cancel_candidate_pending_orders", cancel)
    monkeypatch.setattr(
        monitor, "monitor_promoted_champions",
        lambda: {"completed": 0, "rolled_back": 0, "cancelled_orders": 0, "cancellation_failures": 0},
    )

    result = monitor.monitor_model_rollouts()

    assert result == {
        "monitored": 1, "rolled_back": 1, "promoted": 0,
        "cancelled_orders": 0, "cancellation_failures": 0,
        "promotion_observations_completed": 0, "promotion_rolled_back": 0,
    }
    rollback.assert_called_once()
    assert rollback.call_args.kwargs["expected_candidate_version_id"] == 42
    assert "模拟账户不存在或已停用" in rollback.call_args.kwargs["reason"]
    cancel.assert_called_once_with(account_id=None, candidate_version_id=42)
    assert session.commits == 1
    assert session.closed


def test_candidate_pending_order_cleanup_can_limit_to_pre_promotion_orders(monkeypatch):
    import ashare.ml.model_lifecycle_monitor as monitor

    promoted_at = monitor.now_shanghai_naive()
    captured = {}

    class Result:
        def __init__(self, rows=None, mapping=None):
            self.rows = rows or []
            self.mapping = mapping
        def scalars(self): return self
        def all(self): return self.rows
        def mappings(self): return self
        def one_or_none(self): return self.mapping
    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params):
            sql = str(statement)
            if "FROM ml_stock_pool_paired_comparison_accounts" in sql:
                return Result(mapping=None)
            captured["sql"] = sql
            captured["params"] = params
            return Result(rows=["order-before-promotion"])

    monkeypatch.setattr(monitor, "SessionLocal", Session)
    monkeypatch.setattr(
        "ashare.paper_trading.service.cancel_order",
        lambda order_id: {"status": "cancelled"},
    )

    result = monitor._cancel_candidate_pending_orders(
        account_id="paper-22", candidate_version_id=22,
        created_before=promoted_at,
    )

    assert result == {"cancelled": 1, "failed": 0}
    assert "created_at<=:created_before" in captured["sql"]
    assert captured["params"]["created_before"] == promoted_at


def test_monitor_promoted_champion_rolls_back_when_dedicated_account_is_missing(monkeypatch):
    import ashare.ml.model_lifecycle_monitor as monitor

    row = {
        "owner_id": "owner", "pool_id": "a" * 16, "horizon_days": 5,
        "champion_version_id": 22, "previous_version_id": 11,
        "promoted_at": monitor.now_shanghai_naive() - monitor.timedelta(days=1),
        "account_id": None, "market_source": "baostock",
        "adjust_type": "qfq", "account_status": None,
    }
    locked = {
        "rollout_state": "active", "champion_version_id": 22,
        "previous_version_id": 11,
    }

    class Mappings:
        def all(self):
            return [row]
        def one_or_none(self):
            return locked
    class Result:
        def mappings(self):
            return Mappings()
        def scalar_one_or_none(self):
            return None
    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params=None):
            return Result()
        def commit(self):
            pass

    calls = []
    monkeypatch.setattr(monitor, "SessionLocal", Session)
    monkeypatch.setattr(
        monitor, "rollback_champion",
        lambda session, **kwargs: calls.append(kwargs) or {"state": "rolled_back"},
    )
    monkeypatch.setattr(
        monitor, "_cancel_candidate_pending_orders",
        lambda **kwargs: {"cancelled": 0, "failed": 0},
    )
    # This test verifies the missing champion-account rollback path only.
    # Keep the independent ended-rollout cleanup query outside this fixture.
    monkeypatch.setattr(
        monitor, "_cancel_ended_rollout_pending_orders",
        lambda: {"cancelled": 0, "failed": 0},
    )

    result = monitor.monitor_promoted_champions()

    assert result["rolled_back"] == 1
    assert calls[0]["expected_champion_version_id"] == 22


def test_monitor_promoted_first_champion_without_previous_fails_to_safe_disabled(monkeypatch):
    import ashare.ml.model_lifecycle_monitor as monitor

    row = {
        "owner_id": "owner", "pool_id": "b" * 16, "horizon_days": 10,
        "champion_version_id": 33, "previous_version_id": None,
        "promoted_at": monitor.now_shanghai_naive() - monitor.timedelta(days=1),
        "account_id": None, "market_source": "baostock",
        "adjust_type": "qfq", "account_status": None,
    }
    locked = {
        "rollout_state": "active", "champion_version_id": 33,
        "previous_version_id": None,
    }

    class Mappings:
        def all(self):
            return [row]
        def one_or_none(self):
            return locked
    class Result:
        def mappings(self):
            return Mappings()
    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, statement, params=None):
            return Result()
        def commit(self):
            pass

    calls = []
    monkeypatch.setattr(monitor, "SessionLocal", Session)
    monkeypatch.setattr(
        monitor, "rollback_champion",
        lambda session, **kwargs: calls.append(kwargs) or {"state": "safe_disabled"},
    )
    monkeypatch.setattr(
        monitor, "_cancel_candidate_pending_orders",
        lambda **kwargs: {"cancelled": 0, "failed": 0},
    )

    result = monitor.monitor_promoted_champions()

    assert result["rolled_back"] == 1
    assert calls[0]["expected_champion_version_id"] == 33
    assert calls[0]["expected_previous_version_id"] is None


def test_rollout_execution_rejects_pre_promotion_order_filled_after_promotion():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=12, rejected_count=1,
        fill_count=11, invalid_fee_count=0,
        stale_pre_promotion_fill_count=1,
    )
    assert not healthy
    assert "晋级前候选挂单" in reason



def test_shadow_monitor_waits_for_minimum_nav_days_without_post_promotion_timestamp(monkeypatch):
    """An incomplete shadow NAV window waits; it must not read promoted_at."""
    from datetime import datetime, timedelta
    from ashare.ml import model_lifecycle_monitor as monitor

    now = datetime(2026, 12, 21, 21, 0, 0)
    rollout = {
        "owner_id": "owner-nav",
        "pool_id": "c" * 16,
        "horizon_days": 5,
        "candidate_version_id": 71,
        "rollout_started_at": now - timedelta(days=1),
        "account_id": "paper-nav",
        "market_source": "baostock",
        "adjust_type": "qfq",
        "account_status": "active",
    }

    class Result:
        def __init__(self, rows=None, scalar=None, one=None):
            self.rows = rows or []
            self.scalar = scalar
            self.one_value = one

        def mappings(self):
            return self

        def all(self):
            return self.rows

        def one(self):
            return self.one_value

        def one_or_none(self):
            return self.one_value

        def scalar_one_or_none(self):
            return self.scalar

        def scalar_one(self):
            return self.scalar

        def scalars(self):
            return self

    class Session:
        def __init__(self):
            self.commits = 0
            self.closed = False

        def execute(self, statement, params=None):
            sql = str(statement)
            if "SELECT l.owner_id" in sql:
                return Result(rows=[rollout])
            if "SELECT candidate_version_id FROM ml_stock_pool_model_lifecycle" in sql:
                return Result(scalar=71)
            if "AS order_count" in sql:
                return Result(one={
                    "order_count": 0,
                    "rejected_count": 0,
                    "fill_count": 0,
                    "invalid_fee_count": 0,
                    "unattributed_order_count": 0,
                    "cash_movement_count": 0,
                })
            if "SELECT DISTINCT trade_date FROM trade_calendar" in sql:
                return Result(rows=[now.date()])
            if "SELECT COUNT(*) FROM ml_stock_pool_rollout_nav_snapshots" in sql:
                return Result(scalar=0)
            if "FROM ml_stock_pool_model_audit WHERE owner_id=:owner AND idempotency_key=:key" in sql:
                return Result(one=None)
            raise AssertionError(f"unexpected monitor query: {sql}")

        def commit(self):
            self.commits += 1

        def rollback(self):
            raise AssertionError("shadow monitor should not roll back an incomplete NAV window")

        def close(self):
            self.closed = True

    session = Session()
    monkeypatch.setattr(monitor, "SessionLocal", lambda: session)
    monkeypatch.setattr(monitor, "now_shanghai_naive", lambda: now)
    monkeypatch.setattr(
        monitor, "_cancel_ended_rollout_pending_orders",
        lambda: {"cancelled": 0, "failed": 0},
    )
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_runtime.load_shadow_candidate_model",
        lambda *args, **kwargs: {
            "minimum_samples": 1000,
            "pipeline_fingerprint": "trusted-fingerprint",
            "data_source": "baostock",
            "adjust_type": "qfq",
        },
    )
    monkeypatch.setattr(
        "ashare.ml.stock_pool_pipeline.stock_pool_pipeline_fingerprint",
        lambda **kwargs: "trusted-fingerprint",
    )
    monkeypatch.setattr(
        "ashare.paper_trading.service.reconcile_paper_account",
        lambda account_id: {"promotion_eligible": True},
    )
    monkeypatch.setattr(monitor, "persist_rollout_nav", lambda *args, **kwargs: {})
    monkeypatch.setattr(monitor, "monitor_promoted_champions", lambda: {
        "completed": 0, "rolled_back": 0,
        "cancelled_orders": 0, "cancellation_failures": 0,
    })

    result = monitor.monitor_model_rollouts()

    assert result == {
        "monitored": 1, "rolled_back": 0, "promoted": 0,
        "promotion_observations_completed": 0,
        "promotion_rolled_back": 0,
        "cancelled_orders": 0,
        "cancellation_failures": 0,
    }
    assert session.commits == 1
    assert session.closed


def test_rollout_account_binding_provisions_incumbent_pair_in_same_transaction(monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime
    from ashare.ml import model_lifecycle_monitor as monitor
    from ashare.ml import model_lifecycle_comparison as comparison

    class Result:
        def __init__(self, value=None):
            self.value = value
        def mappings(self):
            return self
        def one_or_none(self):
            return self.value
        def scalar_one_or_none(self):
            return self.value
        def one(self):
            return self.value

    class Session:
        def __init__(self):
            self.statements = []
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext()
        def execute(self, statement, params=None):
            sql = str(statement)
            params = params or {}
            self.statements.append((sql, dict(params)))
            if "FROM app_user_paper_accounts" in sql:
                return Result({
                    "status": "active", "last_execution_date": None,
                    "initial_cash": "100000", "cash_balance": "100000",
                    "reserved_cash": "0",
                })
            if "FROM ml_stock_pool_model_lifecycle" in sql and "SELECT candidate_version_id,champion_version_id" in sql:
                return Result({
                    "candidate_version_id": 201,
                    "champion_version_id": 199,
                    "rollout_started_at": None,
                })
            if "SELECT account_id FROM ml_stock_pool_rollout_accounts" in sql:
                return Result(None)
            if "SELECT id FROM ml_stock_pool_rollout_accounts" in sql and "WHERE account_id=:account" in sql:
                return Result(None)
            if "AS orders" in sql:
                return Result({
                    "orders": 0, "fills": 0, "positions": 0,
                    "cash_movements": 0, "opening_ledger_count": 1,
                })
            if "FROM ml_stock_pool_model_versions" in sql:
                return Result({"artifact_path": "/immutable/candidate.json", "artifact_sha256": "a" * 64})
            return Result()

    session = Session()
    provisioned = []
    monkeypatch.setattr(monitor, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        "ashare.ml.artifact_store.load_model_artifact",
        lambda *args: {"data_source": "baostock", "adjust_type": "qfq"},
    )
    monkeypatch.setattr(monitor, "now_shanghai_naive", lambda: datetime(2026, 12, 21, 9, 30))
    monkeypatch.setattr(
        comparison, "provision_paired_comparison_run",
        lambda active_session, **kwargs: (
            provisioned.append((active_session, kwargs)) or {"comparison_run_id": 44}
        ),
    )

    monitor.bind_rollout_account(
        owner_id="owner-1", pool_id="a" * 16, horizon_days=5, account_id="paper-new",
    )

    assert len(provisioned) == 1
    assert provisioned[0][0] is session
    assert provisioned[0][1] == {
        "owner_id": "owner-1",
        "pool_id": "a" * 16,
        "horizon_days": 5,
        "candidate_version_id": 201,
        "candidate_account_id": "paper-new",
        "common_start_date": date(2026, 12, 21),
    }
    assert any("INSERT INTO ml_stock_pool_rollout_accounts" in sql for sql, _ in session.statements)
    assert any("UPDATE ml_stock_pool_model_lifecycle" in sql for sql, _ in session.statements)


def test_existing_rollout_binding_retries_idempotent_paired_provisioning(monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime
    from ashare.ml import model_lifecycle_monitor as monitor
    from ashare.ml import model_lifecycle_comparison as comparison

    class Result:
        def __init__(self, value=None):
            self.value = value
        def mappings(self):
            return self
        def one_or_none(self):
            return self.value

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext()
        def execute(self, statement, params=None):
            sql = str(statement)
            if "FROM app_user_paper_accounts" in sql:
                return Result({
                    "status": "active", "last_execution_date": None,
                    "initial_cash": "100000", "cash_balance": "100000",
                    "reserved_cash": "0",
                })
            if "FROM ml_stock_pool_model_lifecycle" in sql:
                return Result({
                    "candidate_version_id": 202,
                    "champion_version_id": 200,
                    "rollout_started_at": datetime(2026, 12, 20, 9, 0),
                })
            if "SELECT account_id FROM ml_stock_pool_rollout_accounts" in sql:
                return Result({"account_id": "paper-existing"})
            return Result()

    session = Session()
    provisioned = []
    monkeypatch.setattr(monitor, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        comparison, "provision_paired_comparison_run",
        lambda active_session, **kwargs: (
            provisioned.append((active_session, kwargs)) or {"comparison_run_id": 45}
        ),
    )
    monitor.bind_rollout_account(
        owner_id="owner-1", pool_id="a" * 16, horizon_days=5, account_id="paper-existing",
    )
    assert len(provisioned) == 1
    assert provisioned[0][0] is session
    assert provisioned[0][1]["candidate_version_id"] == 202
    assert provisioned[0][1]["common_start_date"] == date(2026, 12, 20)


def test_ended_paired_baseline_accounts_have_pending_orders_cancelled(monkeypatch):
    from ashare.ml import model_lifecycle_monitor as monitor
    class Result:
        def __init__(self, rows): self.rows=rows
        def mappings(self): return self
        def all(self): return self.rows
        def scalars(self): return self
    class Session:
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def execute(self,statement):
            if "ml_stock_pool_paired_comparison_accounts" in str(statement):
                return Result(["baseline-account"])
            return Result([])
    attempts=[]
    monkeypatch.setattr(monitor,"SessionLocal",lambda:Session())
    monkeypatch.setattr(
        monitor,"_cancel_all_pending_account_orders",
        lambda account_id: attempts.append(account_id) or {"cancelled":2,"failed":0},
    )
    result=monitor._cancel_ended_rollout_pending_orders()
    assert attempts == ["baseline-account"]
    assert result == {"cancelled":2,"failed":0}


def test_shadow_paired_gate_skips_comparison_for_first_champion():
    from ashare.ml.model_lifecycle_monitor import _load_shadow_paired_non_regression

    class UnexpectedSession:
        def execute(self, *args, **kwargs):
            raise AssertionError("first champion must not query an incumbent comparison")

    result = _load_shadow_paired_non_regression(
        UnexpectedSession(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, candidate_version_id=201,
        incumbent_version_id=None, candidate_account_id="candidate-account",
        through_trade_date=date(2026, 12, 21),
    )
    assert result == {"required": False, "ready": True}


def test_shadow_paired_gate_rejects_missing_incumbent_comparison():
    from ashare.ml.model_lifecycle_monitor import _load_shadow_paired_non_regression

    class Result:
        def mappings(self): return self
        def one_or_none(self): return None

    class Session:
        def execute(self, *args, **kwargs): return Result()

    with pytest.raises(ValueError, match="incumbent 指针"):
        _load_shadow_paired_non_regression(
            Session(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, candidate_version_id=201,
            incumbent_version_id=199, candidate_account_id="candidate-account",
            through_trade_date=date(2026, 12, 21),
        )


def test_shadow_paired_gate_waits_for_twenty_complete_paired_days():
    from ashare.ml.model_lifecycle_monitor import _load_shadow_paired_non_regression

    class Result:
        def __init__(self, value): self.value = value
        def mappings(self): return self
        def one_or_none(self): return self.value
        def scalar_one(self): return self.value

    class Session:
        def __init__(self): self.calls = 0
        def execute(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return Result({"id": 44, "incumbent_version_id": 199, "status": "running", "champion_version_id": 199})
            return Result(19)

    result = _load_shadow_paired_non_regression(
        Session(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, candidate_version_id=201,
        incumbent_version_id=199, candidate_account_id="candidate-account",
        through_trade_date=date(2026, 12, 21),
    )
    assert result == {
        "required": True, "ready": False,
        "comparison_run_id": 44, "observation_days": 19,
    }


@pytest.mark.parametrize("passed", [True, False])
def test_shadow_paired_gate_returns_zero_tolerance_decision(monkeypatch, passed):
    from ashare.ml import model_lifecycle_comparison as comparison
    from ashare.ml.model_lifecycle_monitor import _load_shadow_paired_non_regression

    class Result:
        def __init__(self, value): self.value = value
        def mappings(self): return self
        def one_or_none(self): return self.value
        def scalar_one(self): return self.value

    class Session:
        def __init__(self): self.calls = 0
        def execute(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return Result({"id": 44, "incumbent_version_id": 199, "status": "running", "champion_version_id": 199})
            return Result(20)

    expected = {
        "relative_gate": {
            "passed": passed, "regressions": [] if passed else ["sharpe_ratio"],
            "observation_days": 20,
        },
        "candidate_metrics": {"net_return": 0.12},
        "incumbent_metrics": {"net_return": 0.10},
    }
    monkeypatch.setattr(
        comparison, "load_paired_comparison_metrics",
        lambda *args, **kwargs: expected,
    )
    result = _load_shadow_paired_non_regression(
        Session(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, candidate_version_id=201,
        incumbent_version_id=199, candidate_account_id="candidate-account",
        through_trade_date=date(2026, 12, 21),
    )
    assert result["required"] is True
    assert result["ready"] is True
    assert result["relative_gate"]["passed"] is passed
    assert result["comparison_run_id"] == 44


def test_shadow_paired_gate_rejects_stale_incumbent_pointer():
    from ashare.ml.model_lifecycle_monitor import _load_shadow_paired_non_regression

    class Result:
        def mappings(self): return self
        def one_or_none(self):
            return {
                "id": 44, "incumbent_version_id": 198,
                "champion_version_id": 199,
            }

    class Session:
        def execute(self, *args, **kwargs): return Result()

    with pytest.raises(ValueError, match="incumbent 指针"):
        _load_shadow_paired_non_regression(
            Session(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, candidate_version_id=201,
            incumbent_version_id=199, candidate_account_id="candidate-account",
            through_trade_date=date(2026, 12, 21),
        )


def test_promoted_paired_gate_waits_for_minimum_common_days():
    from ashare.ml.model_lifecycle_monitor import _load_promoted_paired_non_regression

    class Result:
        def __init__(self, value): self.value = value
        def mappings(self): return self
        def one_or_none(self): return self.value
        def scalar_one(self): return self.value

    class Session:
        def __init__(self): self.calls = 0
        def execute(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return Result({"id": 55, "incumbent_version_id": 199, "status": "running"})
            return Result(19)

    result = _load_promoted_paired_non_regression(
        Session(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, champion_version_id=201, previous_version_id=199,
        candidate_account_id="candidate-account",
        through_trade_date=date(2026, 12, 21),
    )
    assert result == {
        "required": True, "ready": False,
        "comparison_run_id": 55, "observation_days": 19,
    }


def test_promoted_paired_gate_loads_complete_non_regression_evidence(monkeypatch):
    from ashare.ml import model_lifecycle_comparison as comparison
    from ashare.ml.model_lifecycle_monitor import _load_promoted_paired_non_regression

    class Result:
        def __init__(self, value): self.value = value
        def mappings(self): return self
        def one_or_none(self): return self.value
        def scalar_one(self): return self.value

    class Session:
        def __init__(self): self.calls = 0
        def execute(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return Result({"id": 55, "incumbent_version_id": 199, "status": "running"})
            return Result(20)

    evidence = {
        "relative_gate": {
            "passed": True, "status": "passed",
            "comparison_policy": "zero_tolerance_non_regression",
            "observation_days": 20,
        },
        "candidate_metrics": {"net_return": 0.12, "sharpe_ratio": 1.3, "max_drawdown": 0.1},
        "incumbent_metrics": {"net_return": 0.10, "sharpe_ratio": 1.2, "max_drawdown": 0.12},
    }
    monkeypatch.setattr(
        comparison, "load_paired_comparison_metrics",
        lambda *args, **kwargs: evidence,
    )
    result = _load_promoted_paired_non_regression(
        Session(), owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, champion_version_id=201, previous_version_id=199,
        candidate_account_id="candidate-account",
        through_trade_date=date(2026, 12, 21),
    )
    assert result["ready"] is True
    assert result["comparison_run_id"] == 55
    assert result["relative_gate"]["passed"] is True


def test_promoted_paired_gate_waits_while_comparison_run_is_preparing():
    from ashare.ml.model_lifecycle_monitor import _load_promoted_paired_non_regression

    class Result:
        def mappings(self): return self
        def one_or_none(self):
            return {"id": 44, "incumbent_version_id": 199, "status": "preparing"}

    class Session:
        def execute(self, *args, **kwargs): return Result()

    result = _load_promoted_paired_non_regression(
        Session(), owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
        champion_version_id=201, previous_version_id=199,
        candidate_account_id="candidate-account",
        through_trade_date=date(2026, 12, 21),
    )
    assert result == {"required": True, "ready": False, "comparison_run_id": 44}


def test_promoted_paired_gate_rejects_missing_or_terminal_run():
    from ashare.ml.model_lifecycle_monitor import _load_promoted_paired_non_regression

    class Result:
        def mappings(self): return self
        def one_or_none(self): return None

    class Session:
        def execute(self, *args, **kwargs): return Result()

    with pytest.raises(ValueError, match="缺少与当前 champion/previous"):
        _load_promoted_paired_non_regression(
            Session(), owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
            champion_version_id=201, previous_version_id=199,
            candidate_account_id="candidate-account",
            through_trade_date=date(2026, 12, 21),
        )


def test_mark_candidate_paired_run_terminal_updates_only_live_run():
    from ashare.ml.model_lifecycle_monitor import _mark_candidate_paired_run_terminal

    class Result:
        def scalar_one_or_none(self): return 44

    class Session:
        def __init__(self): self.statements = []
        def execute(self, statement, params=None):
            self.statements.append((str(statement), params or {}))
            return Result()

    session = Session()
    result = _mark_candidate_paired_run_terminal(
        session, owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
        candidate_version_id=201, status="rolled_back",
    )
    assert result == 44
    assert len(session.statements) == 2
    assert "FOR UPDATE" in session.statements[0][0]
    assert "status IN ('preparing','running')" in session.statements[1][0]
    assert session.statements[1][1]["status"] == "rolled_back"


@pytest.mark.parametrize("status", ["rolled_back", "failed", "paused"])
def test_promoted_paired_gate_rejects_non_running_terminal_status(status):
    from ashare.ml.model_lifecycle_monitor import _load_promoted_paired_non_regression

    class Result:
        def mappings(self): return self
        def one_or_none(self):
            return {"id": 44, "incumbent_version_id": 199, "status": status}

    class Session:
        def execute(self, *args, **kwargs): return Result()

    with pytest.raises(ValueError, match="已失败或回滚"):
        _load_promoted_paired_non_regression(
            Session(), owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
            champion_version_id=201, previous_version_id=199,
            candidate_account_id="candidate-account",
            through_trade_date=date(2026, 12, 21),
        )


def test_mark_candidate_paired_run_terminal_is_noop_when_run_missing():
    from ashare.ml.model_lifecycle_monitor import _mark_candidate_paired_run_terminal

    class Result:
        def scalar_one_or_none(self): return None

    class Session:
        def __init__(self): self.statements = []
        def execute(self, statement, params=None):
            self.statements.append((str(statement), params or {}))
            return Result()

    session = Session()
    result = _mark_candidate_paired_run_terminal(
        session, owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
        candidate_version_id=201, status="completed",
    )
    assert result is None
    assert len(session.statements) == 1


def test_shadow_paired_gate_fails_closed_for_terminal_run_before_sample_threshold():
    from ashare.ml.model_lifecycle_monitor import _load_shadow_paired_non_regression

    class Result:
        def mappings(self): return self
        def one_or_none(self):
            return {
                "id": 44, "incumbent_version_id": 199,
                "status": "failed", "champion_version_id": 199,
            }

    class Session:
        def execute(self, *args, **kwargs): return Result()

    with pytest.raises(ValueError, match="已失败、暂停或回滚"):
        _load_shadow_paired_non_regression(
            Session(), owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, candidate_version_id=201,
            incumbent_version_id=199, candidate_account_id="candidate-account",
            through_trade_date=date(2026, 12, 21),
        )


def test_monitor_missing_candidate_rollback_is_scoped_to_empty_candidate_snapshot(monkeypatch):
    from unittest.mock import Mock
    from ashare.ml import model_lifecycle_monitor as monitor

    rollout = {
        "owner_id": "owner-missing", "pool_id": "f" * 16,
        "horizon_days": 5, "candidate_version_id": None,
        "champion_version_id": 22, "rollout_started_at": None,
        "account_id": None, "market_source": "baostock",
        "adjust_type": "qfq", "account_status": None,
    }

    class Result:
        def mappings(self): return self
        def all(self): return [rollout]

    class Session:
        def __init__(self): self.commits = 0
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, statement, params=None):
            assert "SELECT l.owner_id" in str(statement)
            return Result()
        def commit(self): self.commits += 1
        def close(self): pass

    session = Session()
    rollback = Mock(return_value={"state": "active", "champion_version_id": 22, "stale": True})
    monkeypatch.setattr(monitor, "SessionLocal", lambda: session)
    monkeypatch.setattr(monitor, "rollback_champion", rollback)
    monkeypatch.setattr(
        monitor, "_cancel_ended_rollout_pending_orders",
        lambda: {"cancelled": 0, "failed": 0},
    )
    monkeypatch.setattr(
        monitor, "monitor_promoted_champions",
        lambda: {"completed": 0, "rolled_back": 0, "cancelled_orders": 0, "cancellation_failures": 0},
    )

    result = monitor.monitor_model_rollouts()

    assert result["monitored"] == 1
    assert result["rolled_back"] == 0
    assert rollback.call_args.kwargs["expected_candidate_version_id"] == -1
    assert session.commits == 1


def test_execution_assessment_fails_closed_when_pre_promotion_orders_remain_pending():
    from ashare.ml.model_lifecycle_monitor import assess_rollout_execution

    healthy, reason = assess_rollout_execution(
        account_status="active",
        order_count=3,
        rejected_count=0,
        fill_count=1,
        invalid_fee_count=0,
        stale_pre_promotion_pending_count=1,
    )

    assert healthy is False
    assert reason == "晋级前候选挂单未能全部撤销"


def test_execution_assessment_accepts_zero_pre_promotion_pending_orders():
    from ashare.ml.model_lifecycle_monitor import assess_rollout_execution

    healthy, reason = assess_rollout_execution(
        account_status="active",
        order_count=3,
        rejected_count=0,
        fill_count=1,
        invalid_fee_count=0,
        stale_pre_promotion_pending_count=0,
    )

    assert healthy is True
    assert reason == "模拟执行完整性检查通过"


@pytest.mark.parametrize("horizon_days", [True, False, 0, -1, 61, 1.5, "5", None])
def test_rollout_account_binding_rejects_invalid_horizon_before_database_access(
    monkeypatch, horizon_days,
):
    from ashare.ml import model_lifecycle_monitor as monitor

    def unexpected_session():
        raise AssertionError("invalid horizon must be rejected before database access")

    monkeypatch.setattr(monitor, "SessionLocal", unexpected_session)
    with pytest.raises(ValueError, match="identity is invalid"):
        monitor.bind_rollout_account(
            owner_id="owner-1", pool_id="a" * 16,
            horizon_days=horizon_days, account_id="paper-1",
        )


@pytest.mark.parametrize("initial_cash,cash_balance,reserved_cash", [
    ("NaN", "NaN", "0"),
    ("Infinity", "Infinity", "0"),
    ("100000", "NaN", "0"),
    ("100000", "100000", "Infinity"),
    ("not-a-number", "100000", "0"),
])
def test_rollout_account_binding_rejects_non_finite_or_invalid_cash_snapshots(
    monkeypatch, initial_cash, cash_balance, reserved_cash,
):
    from contextlib import nullcontext
    from ashare.ml import model_lifecycle_monitor as monitor

    class Result:
        def mappings(self):
            return self
        def one_or_none(self):
            return {
                "status": "active",
                "last_execution_date": None,
                "initial_cash": initial_cash,
                "cash_balance": cash_balance,
                "reserved_cash": reserved_cash,
            }

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext()
        def execute(self, statement, params=None):
            assert "FROM app_user_paper_accounts" in str(statement)
            return Result()

    monkeypatch.setattr(monitor, "SessionLocal", lambda: Session())
    with pytest.raises(ValueError, match="现金|资金"):
        monitor.bind_rollout_account(
            owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, account_id="paper-invalid-cash",
        )



def test_rollout_execution_rejects_monitor_counters_outside_database_integer_range():
    healthy, reason = assess_rollout_execution(
        account_status="active", order_count=2**63, rejected_count=0,
        fill_count=0, invalid_fee_count=0,
    )
    assert not healthy
    assert "数据无效" in reason


@pytest.mark.parametrize(
    "counter_name",
    [
        "order_count",
        "rejected_count",
        "fill_count",
        "invalid_fee_count",
        "unattributed_order_count",
        "cash_movement_count",
        "reconciliation_failed",
        "stale_pre_promotion_fill_count",
        "stale_pre_promotion_pending_count",
    ],
)
@pytest.mark.parametrize("invalid_value", [True, -1, 2**63])
def test_rollout_execution_rejects_invalid_values_for_every_monitor_counter(
    counter_name, invalid_value,
):
    counters = {
        "order_count": 2,
        "rejected_count": 0,
        "fill_count": 1,
        "invalid_fee_count": 0,
        "unattributed_order_count": 0,
        "cash_movement_count": 0,
        "reconciliation_failed": 0,
        "stale_pre_promotion_fill_count": 0,
        "stale_pre_promotion_pending_count": 0,
    }
    counters[counter_name] = invalid_value

    healthy, reason = assess_rollout_execution(
        account_status="active", **counters,
    )

    assert healthy is False
    assert reason == "模拟交易监控数据无效"



@pytest.mark.parametrize(
    "order_count,rejected_count,expected",
    [
        (9, 3, True),       # Below the minimum sample size: no rate gate.
        (10, 2, True),      # 20% rejection rate.
        (10, 3, False),     # Just above 25%.
        (20, 5, True),      # Exactly 25% is permitted.
        (20, 6, False),     # 30% is rejected.
        (100, 25, True),    # Boundary remains inclusive at scale.
        (100, 26, False),
    ],
)
def test_rollout_execution_rejection_rate_gate_has_explicit_boundaries(
    order_count, rejected_count, expected,
):
    healthy, reason = assess_rollout_execution(
        account_status="active",
        order_count=order_count,
        rejected_count=rejected_count,
        fill_count=order_count - rejected_count,
        invalid_fee_count=0,
    )

    assert healthy is expected
    if expected:
        assert reason == "模拟执行完整性检查通过"
    else:
        assert "拒绝率" in reason


@pytest.mark.parametrize("account_id", [None, "", "   "])
def test_candidate_pending_cleanup_reports_failure_without_bound_account(
    monkeypatch, account_id,
):
    from ashare.ml import model_lifecycle_monitor as monitor

    monkeypatch.setattr(
        monitor, "SessionLocal",
        lambda: pytest.fail("missing account identity must not query orders"),
    )
    assert monitor._cancel_candidate_pending_orders(
        account_id=account_id, candidate_version_id=17,
    ) == {"cancelled": 0, "failed": 1}


def test_candidate_pending_cleanup_without_candidate_is_noop(monkeypatch):
    from ashare.ml import model_lifecycle_monitor as monitor

    monkeypatch.setattr(
        monitor, "SessionLocal",
        lambda: pytest.fail("no candidate means no cleanup query"),
    )
    assert monitor._cancel_candidate_pending_orders(
        account_id=None, candidate_version_id=None,
    ) == {"cancelled": 0, "failed": 0}


@pytest.mark.parametrize("candidate_version_id", [True, 0, -1, 2**63, "17", 17.0])
def test_candidate_pending_cleanup_rejects_invalid_candidate_identity_before_database_access(
    monkeypatch, candidate_version_id,
):
    from ashare.ml import model_lifecycle_monitor as monitor

    monkeypatch.setattr(
        monitor, "SessionLocal",
        lambda: pytest.fail("invalid candidate identity must not query orders"),
    )
    assert monitor._cancel_candidate_pending_orders(
        account_id="paper-1", candidate_version_id=candidate_version_id,
    ) == {"cancelled": 0, "failed": 1}


@pytest.mark.parametrize(
    "binding",
    [
        {"comparison_run_id": 0, "role": "candidate", "model_version_id": 17},
        {"comparison_run_id": 2**63, "role": "candidate", "model_version_id": 17},
        {"comparison_run_id": True, "role": "candidate", "model_version_id": 17},
        {"comparison_run_id": 44, "role": "incumbent", "model_version_id": 17},
        {"comparison_run_id": 44, "role": "candidate", "model_version_id": True},
        {"comparison_run_id": 44, "role": "candidate", "model_version_id": 18},
    ],
)
def test_candidate_pending_cleanup_fails_closed_for_invalid_paired_binding(
    monkeypatch, binding,
):
    from ashare.ml import model_lifecycle_monitor as monitor

    class Result:
        def mappings(self): return self
        def one_or_none(self): return binding

    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, *args, **kwargs): return Result()

    monkeypatch.setattr(monitor, "SessionLocal", lambda: Session())
    assert monitor._cancel_candidate_pending_orders(
        account_id="paper-1", candidate_version_id=17,
    ) == {"cancelled": 0, "failed": 1}


@pytest.mark.parametrize(
    "binding",
    [
        {"comparison_run_id": 0, "role": "candidate", "model_version_id": 17},
        {"comparison_run_id": 2**63, "role": "incumbent", "model_version_id": 17},
        {"comparison_run_id": True, "role": "candidate", "model_version_id": 17},
        {"comparison_run_id": 44, "role": "unknown", "model_version_id": 17},
        {"comparison_run_id": 44, "role": "incumbent", "model_version_id": False},
        {"comparison_run_id": 44, "role": "candidate", "model_version_id": "17"},
    ],
)
def test_legacy_pending_cleanup_rejects_invalid_paired_binding_before_order_query(
    monkeypatch, binding,
):
    from ashare.ml import model_lifecycle_monitor as monitor

    calls = []

    class Result:
        def mappings(self):
            return self

        def one_or_none(self):
            return binding

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, *args, **kwargs):
            calls.append(str(statement))
            if "ml_stock_pool_paired_comparison_accounts" in str(statement):
                return Result()
            pytest.fail("invalid binding must be rejected before querying pending orders")

    monkeypatch.setattr(monitor, "SessionLocal", lambda: Session())
    assert monitor._cancel_all_pending_account_orders("paper-1") == {
        "cancelled": 0, "failed": 1,
    }
    assert len(calls) == 1


@pytest.mark.parametrize(
    "rejected_count,expected_healthy",
    [(3, True), (4, False)],
)
def test_rollout_execution_rejection_rate_uses_exact_quarter_boundary(
    rejected_count, expected_healthy,
):
    healthy, reason = assess_rollout_execution(
        account_status="active",
        order_count=12,
        rejected_count=rejected_count,
        fill_count=12 - rejected_count,
        invalid_fee_count=0,
    )

    assert healthy is expected_healthy
    if not expected_healthy:
        assert "拒绝率" in reason

@pytest.mark.parametrize(
    "value",
    [None, True, -1, 1.5, "3", 2**63],
)
def test_rollout_execution_counter_parser_rejects_noncanonical_values(value):
    from ashare.ml import model_lifecycle_monitor as monitor

    row = {key: 0 for key in monitor._ROLLOUT_COUNTER_FIELDS}
    row["order_count"] = value

    with pytest.raises(ValueError, match="invalid persisted rollout execution counter"):
        monitor._rollout_execution_counters(row)


@pytest.mark.parametrize("value", [None, True, -1, 1.5, "20", 2**63])
def test_strict_rollout_count_rejects_noncanonical_values(value):
    from ashare.ml.model_lifecycle_monitor import _strict_rollout_count

    with pytest.raises(ValueError, match="invalid persisted rollout execution counter"):
        _strict_rollout_count(value, "nav_count")


def test_strict_rollout_count_accepts_zero_and_bigint_boundary():
    from ashare.ml.model_lifecycle_monitor import _strict_rollout_count

    assert _strict_rollout_count(0, "nav_count") == 0
    assert _strict_rollout_count(2**63 - 1, "nav_count") == 2**63 - 1


def test_rollout_execution_counter_parser_accepts_bigint_boundary():
    from ashare.ml import model_lifecycle_monitor as monitor

    row = {key: 0 for key in monitor._ROLLOUT_COUNTER_FIELDS}
    row["order_count"] = 2**63 - 1

    assert monitor._rollout_execution_counters(row)["order_count"] == 2**63 - 1

