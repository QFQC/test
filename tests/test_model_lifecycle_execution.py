import pandas as pd
from decimal import Decimal

import pytest

from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.model_lifecycle_execution import build_rollout_order_plan


def test_paired_market_input_fingerprint_is_shared_and_deterministic():
    from datetime import date
    from ashare.ml.model_lifecycle_execution import _paired_market_snapshot_sha256

    history = pd.DataFrame([
        {"code": "sh600000", "trade_date": "2026-12-18", "close": 10.1, "volume": 1000},
        {"code": "sz000001", "trade_date": "2026-12-18", "close": 12.2, "volume": 2000},
        {"code": "sh600000", "trade_date": "2026-12-21", "close": 10.3, "volume": 1100},
        {"code": "sz000001", "trade_date": "2026-12-21", "close": 12.4, "volume": 2100},
    ])
    args = {
        "stock_pool": ["sh600000", "sz000001"],
        "trade_date": date(2026, 12, 21),
        "source": "baostock",
        "adjust_type": "qfq",
        "limit_source": "baostock",
        "price_limits": [
            {"code": "sh600000", "trade_date": date(2026, 12, 21), "source": "baostock",
             "upper_limit": "11.33", "lower_limit": "9.27", "security_status": "active"},
            {"code": "sz000001", "trade_date": date(2026, 12, 21), "source": "baostock",
             "upper_limit": "13.64", "lower_limit": "11.16", "security_status": "active"},
        ],
    }
    first = _paired_market_snapshot_sha256(
        history, raw_prices={"sh600000": "10.3", "sz000001": "12.4"}, **args,
    )
    replay = _paired_market_snapshot_sha256(
        history.iloc[::-1].reset_index(drop=True),
        raw_prices={"sz000001": "12.4", "sh600000": "10.3"}, **args,
    )
    changed = _paired_market_snapshot_sha256(
        history, raw_prices={"sh600000": "10.4", "sz000001": "12.4"}, **args,
    )
    assert len(first) == 64
    assert first == replay
    assert first != changed


def test_paired_market_input_fingerprint_rejects_future_or_incomplete_history():
    from datetime import date
    from ashare.ml.model_lifecycle_execution import _paired_market_snapshot_sha256

    history = pd.DataFrame([
        {"code": "sh600000", "trade_date": "2026-12-22", "close": 10.1},
    ])
    with pytest.raises(ModelLifecycleError, match="未来行情日期"):
        _paired_market_snapshot_sha256(
            history, stock_pool=["sh600000"], trade_date=date(2026, 12, 21),
            source="baostock", adjust_type="qfq", limit_source="baostock",
            raw_prices={"sh600000": "10.1"},
            price_limits=[{"code": "sh600000", "trade_date": date(2026, 12, 21),
                           "source": "baostock", "upper_limit": "11.11",
                           "lower_limit": "9.09", "security_status": "active"}],
        )
    with pytest.raises(ModelLifecycleError, match="覆盖与股票池不一致"):
        _paired_market_snapshot_sha256(
            history.assign(trade_date="2026-12-21"),
            stock_pool=["sh600000", "sz000001"], trade_date=date(2026, 12, 21),
            source="baostock", adjust_type="qfq", limit_source="baostock",
            raw_prices={"sh600000": "10.1", "sz000001": "12.2"},
        )


def test_rollout_plan_buys_selected_stocks_and_sells_removed_stocks():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}, {"code": "sz000001"}],
        positions=[
            {"code": "sh600001", "quantity": 100, "sellable_quantity": 100},
            {"code": "sh600000", "quantity": 100, "sellable_quantity": 100},
        ],
        prices={"sh600000": "10", "sz000001": "20", "sh600001": "8"},
        equity="100000", available_cash="80000", top_n=2,
    )
    assert any(item["code"] == "sh600001" and item["side"] == "sell" for item in plan)
    buys = [item for item in plan if item["side"] == "buy"]
    assert {item["code"] for item in buys} == {"sh600000", "sz000001"}
    assert all(item["quantity"] % 100 == 0 for item in buys)


def test_rollout_plan_caps_buys_to_available_cash():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}], positions=[],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="1000", top_n=1,
    )
    assert plan == []


def test_rollout_plan_fails_closed_when_any_held_code_lacks_price():
    with pytest.raises(ModelLifecycleError, match="收盘价"):
        build_rollout_order_plan(
            recommendations=[{"code": "sh600000"}],
            positions=[{"code": "sh600001", "quantity": 100, "sellable_quantity": 100}],
            prices={"sh600000": "10"}, equity="10000",
            available_cash="10000", top_n=1,
        )


def test_rollout_plan_accounts_for_minimum_commission_transfer_and_slippage():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}], positions=[],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="1006.00", top_n=1,
    )
    assert plan == []
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}], positions=[],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="1006.02", top_n=1,
    )
    assert len(plan) == 1
    assert plan[0]["quantity"] == 100


def test_rollout_plan_caps_single_stock_weight_at_twenty_percent():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}], positions=[],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="100000", top_n=1,
    )
    assert len(plan) == 1
    assert plan[0]["quantity"] == 2000


def test_rollout_plan_trims_overweight_selected_position():
    plan = build_rollout_order_plan(
        recommendations=[{"code": "sh600000"}],
        positions=[{"code": "sh600000", "quantity": 5000, "sellable_quantity": 3000}],
        prices={"sh600000": "10"}, equity="100000",
        available_cash="50000", top_n=1,
    )
    assert plan == [{
        "code": "sh600000", "side": "sell", "quantity": 3000,
        "limit_price": Decimal("10"),
    }]



def _candidate_artifact():
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint

    return {
        "owner_id": "owner-1",
        "stock_pool_id": "a" * 16,
        "stock_pool": ["sh600000"],
        "horizon": 5,
        "minimum_samples": 1000,
        "pipeline_fingerprint": stock_pool_pipeline_fingerprint(
            horizon=5, minimum_samples=1000,
            data_source="baostock", adjust_type="qfq",
        ),
        "data_source": "baostock",
        "adjust_type": "qfq",
        "training_policy": {
            "frequency": "daily",
            "window_calendar_days": 240,
            "as_of_cutoff": "signal_date_inclusive",
            "future_rows": "forbidden",
            "fundamental_source": "baostock_financial",
            "fundamental_announcement_join": "strictly_before_signal_date",
            "fundamental_missing_values": "zero_after_point_in_time_join",
        },
        "model_version": "probability-v1",
    }


def test_shadow_execution_refits_same_daily_rolling_window_as_walk_forward(monkeypatch):
    import pandas as pd
    from ashare.ml.model_lifecycle_execution import _build_daily_serving_model
    from ashare.ml.stock_pool_pipeline import stock_pool_pipeline_fingerprint

    as_of = pd.Timestamp("2026-12-18")
    history = pd.DataFrame({
        "trade_date": pd.date_range(end=as_of, periods=241, freq="D"),
        "code": ["sh600000"] * 241,
        "close": [10.0] * 241,
        "source": ["baostock"] * 241,
        "adjust_type": ["qfq"] * 241,
    })
    seen = {}

    def fake_train(bars, codes, *, horizon, minimum_samples, owner_id):
        seen["bars"] = bars.copy()
        return {
            "pipeline_fingerprint": stock_pool_pipeline_fingerprint(
                horizon=horizon, minimum_samples=minimum_samples,
                data_source="baostock", adjust_type="qfq",
            ),
            "stock_pool_id": "a" * 16,
        }

    monkeypatch.setattr(
        "ashare.ml.stock_pool_pipeline.train_stock_pool_model", fake_train,
    )
    result = _build_daily_serving_model(
        _candidate_artifact(), history, owner_id="owner-1",
        pool_id="a" * 16, horizon_days=5, as_of_date=as_of,
        source="baostock", adjust_type="qfq",
    )
    assert result["stock_pool_id"] == "a" * 16
    assert seen["bars"]["trade_date"].max().normalize() == as_of
    assert seen["bars"]["trade_date"].min().normalize() <= as_of - pd.Timedelta(days=233)
    assert len(seen["bars"]) == 241


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("owner_id", "another-owner"),
        ("stock_pool_id", "b" * 16),
        ("horizon", 10),
        ("pipeline_fingerprint", "0" * 64),
        ("minimum_samples", True),
        ("training_policy", {}),
    ],
)
def test_shadow_execution_rejects_candidate_pipeline_contract_mismatch(field, value):
    import pandas as pd
    from ashare.ml.model_lifecycle_execution import _build_daily_serving_model

    candidate = _candidate_artifact()
    candidate[field] = value
    history = pd.DataFrame({
        "trade_date": pd.date_range(end="2026-12-18", periods=241, freq="D"),
        "code": ["sh600000"] * 241,
        "close": [10.0] * 241,
        "source": ["baostock"] * 241,
        "adjust_type": ["qfq"] * 241,
    })
    with pytest.raises(ModelLifecycleError):
        _build_daily_serving_model(
            candidate, history, owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, as_of_date=pd.Timestamp("2026-12-18"),
            source="baostock", adjust_type="qfq",
        )


def test_rollout_failure_is_recorded_without_losing_other_rollout_results():
    from ashare.ml.model_lifecycle_execution import _record_rollout_failure

    results = {"failed": 0, "failures": [], "orders_created": 2}
    rollout = {
        "owner_id": "owner-2",
        "pool_id": "a" * 16,
        "candidate_version_id": 42,
    }
    _record_rollout_failure(
        results, rollout, ModelLifecycleError("candidate artifact failed validation"),
    )

    assert results["failed"] == 1
    assert results["orders_created"] == 2
    assert results["failures"] == [{
        "owner_id": "owner-2",
        "pool_id": "a" * 16,
        "candidate_version_id": 42,
        "reason": "candidate artifact failed validation",
    }]


def test_rollout_failure_detail_is_bounded():
    from ashare.ml.model_lifecycle_execution import _record_rollout_failure

    results = {"failed": 0, "failures": []}
    _record_rollout_failure(
        results,
        {"owner_id": "owner-1", "pool_id": "b" * 16, "candidate_version_id": 9},
        ModelLifecycleError("x" * 1000),
    )
    assert len(results["failures"][0]["reason"]) == 500

def test_rollout_failure_details_are_capped_while_total_count_is_preserved():
    from ashare.ml.model_lifecycle_execution import _record_rollout_failure

    results = {"failed": 0, "failures": []}
    rollout = {"owner_id": "owner-1", "pool_id": "c" * 16, "candidate_version_id": 10}
    for _ in range(105):
        _record_rollout_failure(results, rollout, ModelLifecycleError("invalid candidate"))

    assert results["failed"] == 105
    assert len(results["failures"]) == 100


def test_failed_rollout_is_rolled_back_and_candidate_orders_are_cancelled(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    import ashare.ml.model_lifecycle as lifecycle
    import ashare.ml.model_lifecycle_execution as execution
    import ashare.ml.model_lifecycle_monitor as monitor

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext()

    rollback = Mock(return_value={"state": "safe_disabled", "stale": False})
    cancel = Mock(return_value={"cancelled": 2, "failed": 1})
    monkeypatch.setattr(execution, "SessionLocal", lambda: Session())
    monkeypatch.setattr(lifecycle, "rollback_champion", rollback)
    monkeypatch.setattr(monitor, "_cancel_candidate_pending_orders", cancel)

    result = execution._rollback_failed_rollout(
        owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
        candidate_version_id=42, account_id="paper-1",
        reason="invalid candidate execution",
    )

    assert result == {
        "rolled_back": True, "cancelled": 2, "cancellation_failures": 1,
    }
    rollback.assert_called_once()
    assert rollback.call_args.kwargs["expected_candidate_version_id"] == 42
    cancel.assert_called_once_with(account_id="paper-1", candidate_version_id=42)


def test_stale_failed_rollout_does_not_cancel_orders_again(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    import ashare.ml.model_lifecycle as lifecycle
    import ashare.ml.model_lifecycle_execution as execution
    import ashare.ml.model_lifecycle_monitor as monitor

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext()

    rollback = Mock(return_value={"state": "active", "stale": True})
    cancel = Mock()
    monkeypatch.setattr(execution, "SessionLocal", lambda: Session())
    monkeypatch.setattr(lifecycle, "rollback_champion", rollback)
    monkeypatch.setattr(monitor, "_cancel_candidate_pending_orders", cancel)

    result = execution._rollback_failed_rollout(
        owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
        candidate_version_id=42, account_id="paper-1",
        reason="late candidate error",
    )

    assert result == {
        "rolled_back": False, "cancelled": 0, "cancellation_failures": 0,
    }
    cancel.assert_not_called()


def test_failed_rollout_without_candidate_id_only_rolls_back_matching_shadow_state(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    import ashare.ml.model_lifecycle as lifecycle
    import ashare.ml.model_lifecycle_execution as execution
    import ashare.ml.model_lifecycle_monitor as monitor

    class Result:
        def mappings(self):
            return self
        def one_or_none(self):
            return {"candidate_version_id": None, "rollout_state": "shadow"}

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext()
        def execute(self, statement, params):
            assert "FOR UPDATE" in str(statement)
            return Result()

    rollback = Mock(return_value={"state": "safe_disabled", "stale": False})
    cancel = Mock(return_value={"cancelled": 0, "failed": 0})
    monkeypatch.setattr(execution, "SessionLocal", lambda: Session())
    monkeypatch.setattr(lifecycle, "rollback_champion", rollback)
    monkeypatch.setattr(monitor, "_cancel_candidate_pending_orders", cancel)

    result = execution._rollback_failed_rollout(
        owner_id="owner-1", pool_id="a" * 16, horizon_days=5,
        candidate_version_id=None, account_id="paper-1",
        reason="missing candidate id",
    )

    assert result["rolled_back"] is True
    rollback.assert_called_once()
    assert rollback.call_args.kwargs["idempotency_key"] == (
        f"execution-failed:missing-candidate:{'a' * 16}:5"
    )


def test_active_champion_execution_failure_uses_expected_champion_rollback(monkeypatch):
    from contextlib import nullcontext
    import ashare.ml.model_lifecycle_execution as execution

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext(self)

    captured = {}
    monkeypatch.setattr(execution, "SessionLocal", Session)
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle.rollback_champion",
        lambda session, **kwargs: captured.update(kwargs) or {"state": "rolled_back"},
    )
    monkeypatch.setattr(
        "ashare.ml.model_lifecycle_monitor._cancel_candidate_pending_orders",
        lambda **kwargs: {"cancelled": 0, "failed": 0},
    )

    result = execution._rollback_failed_rollout(
        owner_id="owner", pool_id="a" * 16, horizon_days=5,
        candidate_version_id=22, account_id="paper-22",
        reason="active champion execution failed", rollout_state="active",
        expected_previous_version_id=11,
    )

    assert result["rolled_back"] is True
    assert captured["expected_champion_version_id"] == 22
    assert captured["expected_previous_version_id"] == 11
    assert captured.get("expected_candidate_version_id") is None


def test_paired_incumbent_side_executes_and_stages_orders_with_exact_role_tag(monkeypatch):
    from contextlib import nullcontext
    from datetime import date, datetime
    from ashare.ml import model_lifecycle_execution as execution

    class Result:
        def __init__(self, *, rows=None, scalar=None, mapping=None):
            self.rows = rows or []
            self.scalar = scalar
            self.mapping = mapping
        def scalars(self): return self
        def all(self): return self.rows
        def scalar_one(self): return self.scalar
        def scalar_one_or_none(self): return self.scalar
        def mappings(self): return self
        def one_or_none(self): return self.mapping
    class Session:
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def execute(self,statement,params=None):
            sql=str(statement)
            if "SELECT DISTINCT code FROM paper_orders" in sql:
                return Result(rows=[])
            if "SELECT COUNT(*) FROM paper_orders" in sql:
                return Result(scalar=0)
            if "SELECT MIN(trade_date)" in sql:
                return Result(scalar=date(2026,12,22))
            if "SELECT cash_balance,reserved_cash,status" in sql:
                return Result(mapping={"cash_balance":"100000","reserved_cash":"0","status":"active"})
            if "SELECT code,quantity,sellable_quantity" in sql:
                return Result(rows=[])
            if "daily_bars" in sql:
                return Result(rows=[{"code":"sh600000","close":"10"}])
            raise AssertionError(sql)

    calls=[]
    session=Session()
    monkeypatch.setattr(execution,"SessionLocal",lambda:session)
    monkeypatch.setattr(execution,"now_shanghai_naive",lambda:datetime(2026,12,21,18,0))
    monkeypatch.setattr(execution,"_build_daily_serving_model",lambda *args,**kwargs:{"daily":True})
    monkeypatch.setattr(
        "ashare.ml.stock_pool_pipeline.recommend_stock_pool",
        lambda *args,**kwargs:[{"code":"sh600000"}],
    )
    monkeypatch.setattr(
        "ashare.paper_trading.service.execute_paper_orders_for_day",
        lambda *args,**kwargs: calls.append(("execute",kwargs)) or {"orders":[]},
    )
    monkeypatch.setattr(
        "ashare.paper_trading.service.submit_limit_order",
        lambda **kwargs: calls.append(("submit",kwargs)) or {"status":"pending"},
    )
    result=execution._execute_paired_incumbent_side(
        model={"deployment_params":{"top_n":1,"min_probability":0.6},
               "stock_pool":["sh600000"]},
        history=object(),latest_date=date(2026,12,21),source="baostock",
        adjust_type="qfq",owner_id="owner-1",pool_id="a"*16,horizon_days=5,
        account_id="baseline-account",comparison_run_id=55,model_version_id=90,
        limit_source="baostock",
    )
    assert result["deferred"] is False
    assert result["orders_created"] == 0
    assert len(result["plan"]) == 1
    assert result["next_date"] == date(2026,12,22)
    created = execution._submit_paired_incumbent_order_plan(
        plan=result["plan"], next_date=result["next_date"],
        account_id="baseline-account", comparison_run_id=55, model_version_id=90,
    )
    assert created == 1
    execute_call=next(args for name,args in calls if name=="execute")
    submit_call=next(args for name,args in calls if name=="submit")
    assert execute_call["paired_comparison_run_id"] == 55
    assert execute_call["paired_comparison_role"] == "incumbent"
    assert execute_call["paired_model_version_id"] == 90
    assert submit_call["reason"].startswith("stock-pool-pair:55:incumbent:90;")
    assert submit_call["paired_comparison_role"] == "incumbent"
    assert submit_call["paired_model_version_id"] == 90


def test_paired_incumbent_side_defers_when_prior_orders_remain_open(monkeypatch):
    from datetime import date
    from ashare.ml import model_lifecycle_execution as execution
    class Result:
        def __init__(self, rows=None, scalar=None): self.rows=rows or []; self.scalar=scalar
        def scalars(self): return self
        def all(self): return self.rows
        def scalar_one(self): return self.scalar
    class Session:
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def execute(self,statement,params=None):
            sql=str(statement)
            if "SELECT DISTINCT code FROM paper_orders" in sql: return Result(rows=["sh600000"])
            if "SELECT COUNT(DISTINCT code) FROM daily_price_limits" in sql: return Result(scalar=1)
            if "SELECT COUNT(*) FROM paper_orders" in sql: return Result(scalar=1)
            raise AssertionError(sql)
    calls=[]
    monkeypatch.setattr(execution,"SessionLocal",lambda:Session())
    monkeypatch.setattr(execution,"_build_daily_serving_model",lambda *args,**kwargs:{"serving":True})
    monkeypatch.setattr(
        "ashare.paper_trading.service.execute_paper_orders_for_day",
        lambda *args,**kwargs: calls.append(kwargs) or {"orders":[]},
    )
    result=execution._execute_paired_incumbent_side(
        model={"deployment_params":{"top_n":1,"min_probability":0.6},
               "stock_pool":["sh600000"]},
        history=object(),latest_date=date(2026,12,21),source="baostock",
        adjust_type="qfq",owner_id="owner-1",pool_id="a"*16,horizon_days=5,
        account_id="baseline-account",comparison_run_id=55,model_version_id=90,
        limit_source="baostock",
    )
    assert result["deferred"] is True
    assert result["orders_created"] == 0
    assert len(calls) == 1


@pytest.mark.parametrize(("active_orders","available_limits","expected"),[
    ([],0,True),
    (["sh600000"],1,True),
    (["sh600000","sz000001"],1,False),
])
def test_paired_account_order_preflight_requires_complete_price_limits(
    active_orders,available_limits,expected,monkeypatch,
):
    from datetime import date
    from ashare.ml import model_lifecycle_execution as execution
    class Result:
        def __init__(self,rows=None,scalar=None): self.rows=rows or []; self.scalar=scalar
        def scalars(self): return self
        def all(self): return self.rows
        def scalar_one(self): return self.scalar
    class Session:
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def execute(self,statement,params=None):
            if "SELECT DISTINCT code FROM paper_orders" in str(statement):
                return Result(rows=active_orders)
            return Result(scalar=available_limits)
    monkeypatch.setattr(execution,"SessionLocal",lambda:Session())
    assert execution._paired_account_orders_have_limits(
        account_id="paired-account",trade_date=date(2026,12,21),
        limit_source="baostock",
    ) is expected


def test_paired_market_input_fingerprint_rejects_missing_same_day_or_price_limit_coverage():
    from datetime import date
    from ashare.ml.model_lifecycle_execution import _paired_market_snapshot_sha256

    trade_date = date(2026, 12, 21)
    history = pd.DataFrame([
        {"code": "sh600000", "trade_date": "2026-12-18", "close": 10.1},
        {"code": "sh600000", "trade_date": "2026-12-21", "close": 10.3},
        {"code": "sz000001", "trade_date": "2026-12-18", "close": 12.2},
    ])
    limits = [
        {"code": "sh600000", "trade_date": trade_date, "source": "baostock",
         "upper_limit": "11.33", "lower_limit": "9.27", "security_status": "active"},
        {"code": "sz000001", "trade_date": trade_date, "source": "baostock",
         "upper_limit": "13.64", "lower_limit": "11.16", "security_status": "active"},
    ]
    with pytest.raises(ModelLifecycleError, match="缺少股票池当日共同行情"):
        _paired_market_snapshot_sha256(
            history, stock_pool=["sh600000", "sz000001"], trade_date=trade_date,
            source="baostock", adjust_type="qfq", limit_source="baostock",
            raw_prices={"sh600000": "10.3", "sz000001": "12.4"},
            price_limits=limits,
        )
    complete_history = pd.concat([
        history,
        pd.DataFrame([{"code": "sz000001", "trade_date": "2026-12-21", "close": 12.4}]),
    ], ignore_index=True)
    with pytest.raises(ModelLifecycleError, match="涨跌停数据未完整覆盖"):
        _paired_market_snapshot_sha256(
            complete_history, stock_pool=["sh600000", "sz000001"], trade_date=trade_date,
            source="baostock", adjust_type="qfq", limit_source="baostock",
            raw_prices={"sh600000": "10.3", "sz000001": "12.4"},
            price_limits=limits[:1],
        )


def test_paired_order_batch_rejects_role_tagged_orders_with_unexpected_client_ids(monkeypatch):
    from datetime import date, datetime
    from ashare.ml import model_lifecycle_comparison as comparison
    from ashare.ml import model_lifecycle_execution as execution

    trade_date = date(2026, 12, 22)
    candidate_plan = [{"code": "sh600000", "side": "buy", "quantity": 100, "limit_price": "10.0000"}]
    incumbent_plan = [{"code": "sh600000", "side": "buy", "quantity": 100, "limit_price": "10.0000"}]
    run = {
        "status": "running",
        "order_batch_trade_date": trade_date,
        "order_batch_status": "staged",
        "candidate_version_id": 101,
        "incumbent_version_id": 90,
        "candidate_order_count": 1,
        "incumbent_order_count": 1,
        "candidate_orders_sha256": comparison.paired_order_plan_sha256(candidate_plan),
        "incumbent_orders_sha256": comparison.paired_order_plan_sha256(incumbent_plan),
    }
    rows_by_account = {
        "candidate-account": [{
            **candidate_plan[0], "status": "pending", "expires_on": trade_date,
            "created_at": datetime(2026, 12, 21, 18, 0),
            "client_order_id": "unexpected-client-id",
        }],
        "incumbent-account": [{
            **incumbent_plan[0], "status": "pending", "expires_on": trade_date,
            "created_at": datetime(2026, 12, 21, 18, 0),
            "client_order_id": "paired-77-incumbent-90-2026-12-22-sh600000-buy",
        }],
    }

    class Result:
        def __init__(self, value=None, rows=None):
            self.value = value
            self.rows = rows or []
        def mappings(self): return self
        def one_or_none(self): return self.value
        def all(self): return self.rows
        def scalar_one(self): return self.value

    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, statement, params=None):
            sql = str(statement)
            params = params or {}
            if "FROM ml_stock_pool_paired_comparison_runs" in sql and "SELECT status" in sql:
                return Result(value=run)
            if "SELECT COUNT(*) FROM paper_orders" in sql and "reason NOT LIKE" in sql:
                return Result(value=0)
            if "SELECT code,side,quantity,limit_price,status,expires_on,created_at" in sql:
                return Result(rows=rows_by_account[params["account"]])
            if "SELECT COUNT(*) FROM paper_orders" in sql:
                return Result(value=0)
            raise AssertionError(sql)

    monkeypatch.setattr(execution, "SessionLocal", Session)
    with pytest.raises(ModelLifecycleError, match="归属"):
        execution._paired_order_batch_ready(
            comparison_run_id=77,
            candidate_account_id="candidate-account",
            incumbent_account_id="incumbent-account",
            trade_date=trade_date,
        )


def test_paired_order_batch_recovery_ignores_valid_prior_batch_orders(monkeypatch):
    from datetime import date, datetime, timedelta
    from ashare.ml import model_lifecycle_comparison as comparison
    from ashare.ml import model_lifecycle_execution as execution

    current_date = date(2026, 12, 22)
    previous_date = date(2026, 12, 21)
    plan = [{"code": "sh600000", "side": "buy", "quantity": 100, "limit_price": "10.0000"}]
    run = {
        "status": "running",
        "order_batch_trade_date": current_date,
        "order_batch_status": "staged",
        "candidate_version_id": 101,
        "incumbent_version_id": 90,
        "candidate_order_count": 1,
        "incumbent_order_count": 1,
        "candidate_orders_sha256": comparison.paired_order_plan_sha256(plan),
        "incumbent_orders_sha256": comparison.paired_order_plan_sha256(plan),
    }

    def order(role, version, day, status):
        return {
            **plan[0],
            "status": status,
            "expires_on": day,
            "created_at": datetime.combine(day, datetime.min.time()).replace(hour=18) - timedelta(days=1),
            "client_order_id": f"paired-77-{role}-{version}-{day.isoformat()}-sh600000-buy",
        }

    rows_by_account = {
        "candidate-account": [
            order("candidate", 101, previous_date, "filled"),
            order("candidate", 101, current_date, "pending"),
        ],
        "incumbent-account": [
            order("incumbent", 90, previous_date, "filled"),
            order("incumbent", 90, current_date, "pending"),
        ],
    }

    class Result:
        def __init__(self, value=None, rows=None):
            self.value = value
            self.rows = rows or []
        def mappings(self): return self
        def one_or_none(self): return self.value
        def all(self): return self.rows
        def scalar_one(self): return self.value

    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, statement, params=None):
            sql = str(statement)
            params = params or {}
            if "FROM ml_stock_pool_paired_comparison_runs" in sql and "SELECT status" in sql:
                return Result(value=run)
            if "SELECT COUNT(*) FROM paper_orders" in sql and "reason NOT LIKE" in sql:
                return Result(value=0)
            if "SELECT code,side,quantity,limit_price,status,expires_on,created_at" in sql:
                return Result(rows=rows_by_account[params["account"]])
            if "SELECT COUNT(*) FROM paper_orders" in sql:
                return Result(value=0)
            raise AssertionError(sql)

    monkeypatch.setattr(execution, "SessionLocal", Session)
    assert execution._paired_order_batch_ready(
        comparison_run_id=77,
        candidate_account_id="candidate-account",
        incumbent_account_id="incumbent-account",
        trade_date=current_date,
    ) is True
