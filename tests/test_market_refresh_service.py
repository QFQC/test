from datetime import date, timedelta

import pytest

from ashare.database import CollectLog, CollectTask, SessionLocal, now_shanghai_naive
from ashare.data import market_refresh_service as service

PLAN = {
    "scope": "codes",
    "mode": "history",
    "source": "baostock",
    "adjust_type": "qfq",
    "start_date": "2026-12-01",
    "end_date": "2026-12-15",
    "total_count": 1,
    "planned_count": 1,
    "skipped_count": 0,
    "groups": [{
        "start_date": "2026-12-01",
        "end_date": "2026-12-15",
        "codes": ["sh600000"],
        "count": 1,
    }],
    "skipped": [],
}


def _create_parent():
    return service.create_market_refresh({
        "scope": "codes",
        "codes": ["sh600000"],
        "mode": "incremental",
        "calendar_start_date": "2020-01-01",
        "calendar_end_date": "2026-12-17",
    })


def _cleanup(task_id):
    session = SessionLocal()
    try:
        session.query(CollectLog).filter_by(task_id=task_id).delete(
            synchronize_session=False
        )
        task = session.get(CollectTask, task_id)
        if task is not None:
            session.delete(task)
        session.commit()
    finally:
        session.close()


def test_snapshot_options_preserves_supported_adjustment_type():
    options = service._snapshot_options({
        "scope": "codes",
        "codes": ["sh600000"],
        "adjust_type": "none",
    })
    assert options["adjust_type"] == "none"
    with pytest.raises(ValueError, match="adjust_type"):
        service._snapshot_options({
            "scope": "codes",
            "codes": ["sh600000"],
            "adjust_type": "raw",
        })


def test_create_market_refresh_persists_parent_and_created_event():
    created = _create_parent()
    try:
        detail = service.get_market_refresh_detail(created["task_id"])

        assert detail is not None
        assert detail["status"] == "running"
        assert detail["lease_version"] == 1
        assert detail["state"]["options"]["scope"] == "codes"
        assert detail["state"]["options"]["codes"] == ["sh600000"]
        assert [event["event_type"] for event in detail["events"]] == ["created"]
    finally:
        _cleanup(created["task_id"])


def test_bounded_parent_detail_streams_all_events_but_returns_only_recent_tail():
    created = _create_parent()
    task_id = created["task_id"]
    try:
        service._set_status(
            task_id, created["worker_id"], created["lease_version"], "completed"
        )

        full_detail = service.get_market_refresh_detail(task_id)
        bounded_detail = service.get_market_refresh_detail(task_id, event_limit=1)

        assert bounded_detail["event_count"] == full_detail["event_count"] == 2
        assert bounded_detail["events_returned"] == 1
        assert bounded_detail["events_truncated"] is True
        assert bounded_detail["events"] == full_detail["events"][-1:]
        assert bounded_detail["state"] == full_detail["state"]
        assert bounded_detail["state"]["status"] == "completed"
    finally:
        _cleanup(task_id)


def test_parent_claim_rejects_active_lease_then_claims_stale_worker():
    created = _create_parent()
    task_id = created["task_id"]
    try:
        with pytest.raises(RuntimeError, match="仍由其他执行器持有"):
            service._claim_parent(task_id)

        session = SessionLocal()
        try:
            task = session.get(CollectTask, task_id)
            task.heartbeat_at = now_shanghai_naive() - timedelta(
                seconds=service.STALE_SECONDS + 1
            )
            session.commit()
        finally:
            session.close()

        worker_id, lease_version = service._claim_parent(task_id)
        detail = service.get_market_refresh_detail(task_id)

        assert worker_id
        assert lease_version == 2
        assert detail["status"] == "resuming"
        assert detail["worker_id"] == worker_id
        assert detail["lease_version"] == 2

        with pytest.raises(RuntimeError, match="仍由其他执行器持有"):
            service._claim_parent(task_id)
    finally:
        _cleanup(task_id)


def test_resume_market_refresh_claims_parent_and_replays_under_new_lease(monkeypatch):
    created = _create_parent()
    task_id = created["task_id"]
    try:
        session = SessionLocal()
        try:
            task = session.get(CollectTask, task_id)
            task.status = "interrupted"
            task.worker_id = None
            task.heartbeat_at = None
            session.commit()
        finally:
            session.close()

        calls = {}

        def fake_run(task_id, worker_id, lease_version):
            calls.update({
                "task_id": task_id,
                "worker_id": worker_id,
                "lease_version": lease_version,
            })
            return {"task_id": task_id, "status": "completed"}

        monkeypatch.setattr(service, "run_market_refresh", fake_run)
        result = service.resume_market_refresh(task_id)
        detail = service.get_market_refresh_detail(task_id)

        assert result == {"task_id": task_id, "status": "completed"}
        assert calls["task_id"] == task_id
        assert calls["lease_version"] == 2
        assert detail["status"] == "resuming"
        assert detail["lease_version"] == 2
        assert detail["events"][-1]["event_type"] == "parent_status"
        assert detail["events"][-1]["payload"]["status"] == "resuming"
    finally:
        _cleanup(task_id)


def test_parent_final_status_releases_lease_and_is_evented():
    created = _create_parent()
    task_id = created["task_id"]
    try:
        service._set_status(
            task_id, created["worker_id"], created["lease_version"], "completed"
        )
        detail = service.get_market_refresh_detail(task_id)

        assert detail["status"] == "completed"
        assert detail["worker_id"] is None
        assert detail["events"][-1]["event_type"] == "parent_status"
        assert detail["events"][-1]["payload"]["status"] == "completed"
    finally:
        _cleanup(task_id)

def test_quality_scope_uses_each_incremental_group_start_date():
    scopes = service._quality_scopes({
        "start_date": "2020-01-01",
        "end_date": "2026-12-17",
        "groups": [
            {
                "start_date": "2026-12-15",
                "end_date": "2026-12-17",
                "codes": ["sh.600000"],
            },
            {
                "start_date": "2026-12-01",
                "end_date": "2026-12-17",
                "codes": ["sz.000001"],
            },
        ],
    })

    assert scopes == [
        (["sh600000"], date(2026, 12, 15), date(2026, 12, 17), "qfq"),
        (["sz000001"], date(2026, 12, 1), date(2026, 12, 17), "qfq"),
    ]




@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"scope": "pool", "pool_id": 0}, "正整数 pool_id"),
        ({"scope": "pool", "pool_id": True}, "正整数 pool_id"),
        ({"scope": "codes", "codes": "sh600000"}, "股票代码列表"),
        ({"scope": "codes", "codes": ["sh600000", ""]}, "股票代码列表"),
        ({"scope": "codes", "codes": ["sh600000", "sh600000"]}, "重复股票代码"),
        ({"active_only": 1}, "active_only 必须是布尔值"),
        ({"calendar_start_date": "2026-02-30"}, "calendar_start_date"),
        (
            {"calendar_start_date": "2026-12-18", "calendar_end_date": "2026-12-17"},
            "不能晚于",
        ),
        (
            {"mode": "history", "start_date": "2026-12-18", "end_date": "2026-12-17"},
            "start_date 不能晚于 end_date",
        ),
        ({"mode": "history", "start_date": "20261217"}, "YYYY-MM-DD"),
    ],
)
def test_snapshot_options_reject_invalid_parameters_before_task_creation(
    options, message
):
    with pytest.raises(ValueError, match=message):
        service._snapshot_options(options)


def test_snapshot_options_normalizes_date_strings_and_preserves_codes():
    result = service._snapshot_options({
        "scope": "codes",
        "codes": ["sh.600000", "sz.000001"],
        "mode": "history",
        "start_date": "2026-01-01",
        "end_date": "2026-12-17",
        "calendar_start_date": "2020-01-01",
        "calendar_end_date": "2026-12-17",
    })

    assert result["start_date"] == "2026-01-01"
    assert result["end_date"] == "2026-12-17"
    assert result["codes"] == ["sh.600000", "sz.000001"]



def test_snapshot_options_reject_unknown_fields():
    with pytest.raises(ValueError, match="未知字段"):
        service._snapshot_options({"scpoe": "all"})



def test_create_market_refresh_rejects_overlapping_active_parent():
    created = _create_parent()
    try:
        with pytest.raises(RuntimeError, match="已有行情刷新父任务正在执行"):
            service.create_market_refresh({
                "scope": "codes",
                "codes": ["sz000001"],
                "mode": "incremental",
                "calendar_start_date": "2020-01-01",
                "calendar_end_date": "2026-12-17",
            })
        detail = service.get_market_refresh_detail(created["task_id"])
        assert detail["status"] == "running"
    finally:
        _cleanup(created["task_id"])



def test_resume_closes_abandoned_stage_before_replaying(monkeypatch):
    created = _create_parent()
    task_id = created["task_id"]
    try:
        session = SessionLocal()
        try:
            task = session.get(CollectTask, task_id)
            task.status = "interrupted"
            task.worker_id = None
            task.heartbeat_at = None
            from ashare.data.market_refresh_events import append_event
            append_event(
                session, task_id, "stage_started",
                {"stage": "stock_basic"},
            )
            session.commit()
        finally:
            session.close()

        captured = {}

        def fake_run(parent_id, worker_id, lease_version):
            session = SessionLocal()
            try:
                events = service.read_events(session, parent_id)
                state = service.rebuild_state(events)
                captured["events"] = events
                captured["state"] = state
            finally:
                session.close()
            return {"task_id": parent_id, "status": "completed"}

        monkeypatch.setattr(service, "run_market_refresh", fake_run)
        result = service.resume_market_refresh(task_id)

        assert result["status"] == "completed"
        assert captured["state"]["stage_status"]["stock_basic"] == "failed"
        assert captured["state"]["stage"] == "stock_basic"
        assert [event["event_type"] for event in captured["events"]][-2:] == [
            "stage_failed", "parent_status",
        ]
        assert captured["events"][-2]["payload"]["error"] == (
            "previous worker interrupted before stage completion"
        )
    finally:
        _cleanup(task_id)


@pytest.mark.parametrize(
    "options,message",
    [
        ({"scope": "all", "pool_id": 7}, "仅 scope=pool"),
        ({"scope": "all", "codes": ["sh600000"]}, "仅 scope=codes"),
        ({"scope": "pool", "pool_id": 7, "codes": ["sh600000"]}, "仅 scope=codes"),
        ({"scope": "codes", "codes": ["sh600000"], "pool_id": 7}, "仅 scope=pool"),
    ],
)
def test_snapshot_options_reject_scope_filters_that_would_be_ignored(
    options, message
):
    with pytest.raises(ValueError, match=message):
        service._snapshot_options(options)



def test_snapshot_options_validates_include_current_trade_day():
    result = service._snapshot_options({
        "scope": "codes",
        "codes": ["sh600000"],
        "mode": "incremental",
        "include_current_trade_day": True,
    })
    assert result["include_current_trade_day"] is True

    with pytest.raises(ValueError, match="必须是布尔值"):
        service._snapshot_options({
            "scope": "codes",
            "codes": ["sh600000"],
            "mode": "incremental",
            "include_current_trade_day": "true",
        })

    with pytest.raises(ValueError, match="仅适用于 incremental"):
        service._snapshot_options({
            "scope": "codes",
            "codes": ["sh600000"],
            "mode": "history",
            "start_date": "2026-01-01",
            "include_current_trade_day": True,
        })

    with pytest.raises(ValueError, match="不能与显式 end_date"):
        service._snapshot_options({
            "scope": "codes",
            "codes": ["sh600000"],
            "mode": "incremental",
            "end_date": "2026-12-17",
            "include_current_trade_day": True,
        })


@pytest.mark.parametrize(
    ("resolved_trade_day", "expected"),
    [
        (date(2026, 12, 18), "2026-12-18"),
        (date(2026, 12, 17), "2026-12-17"),
    ],
)
def test_daily_plan_options_resolves_current_or_previous_trading_day(
    monkeypatch, resolved_trade_day, expected
):
    from ashare.data import trade_calendar_service

    calls = []

    def fake_previous_trade_day(value, market, include_current):
        calls.append((value, market, include_current))
        return resolved_trade_day

    monkeypatch.setattr(service, "_today", lambda: date(2026, 12, 18))
    monkeypatch.setattr(
        trade_calendar_service, "previous_trade_day", fake_previous_trade_day
    )

    options = service._daily_plan_options({
        "mode": "incremental",
        "include_current_trade_day": True,
    })

    assert options["end_date"] == expected
    assert calls == [(date(2026, 12, 18), "CN", True)]


def test_daily_plan_options_preserves_manual_date_rules_without_scheduler_flag():
    options = service._daily_plan_options({
        "mode": "incremental",
        "end_date": None,
    })

    assert options["end_date"] is None



def test_market_quality_audit_processes_one_security_per_bounded_batch(monkeypatch):
    from types import SimpleNamespace

    class FakeQuery:
        def __init__(self, rows):
            self.rows = rows

        def filter(self, *conditions):
            return self

        def order_by(self, *columns):
            return self

        def all(self):
            return list(self.rows)

    class FakeSession:
        def __init__(self):
            self.queries = 0
            self.expunge_calls = 0
            self.closed = False

        def begin(self):
            from contextlib import nullcontext
            return nullcontext()

        def query(self, model):
            self.queries += 1
            code = "sh600000" if self.queries == 1 else "sz000001"
            return FakeQuery([SimpleNamespace(
                code=code,
                trade_date=date(2026, 12, 17),
                open=10.0,
                high=10.0,
                low=10.0,
                close=10.0,
                volume=100.0,
                amount=1000.0,
                preclose=10.0,
                turn=1.0,
                tradestatus=1,
                pct_chg=0.0,
                source="baostock",
                adjust_type="qfq",
            )])

        def expunge_all(self):
            self.expunge_calls += 1

        def close(self):
            self.closed = True

    fake_session = FakeSession()
    monkeypatch.setattr(service, "SessionLocal", lambda: fake_session)
    monkeypatch.setattr(
        service,
        "_iter_market_quality_audit_batches",
        lambda scopes: iter([
            [{"code": "sh600000", "trade_date": date(2026, 12, 17)}],
            [{"code": "sz000001", "trade_date": date(2026, 12, 17)}],
        ]),
    )
    calls = []
    lease_checks = []
    monkeypatch.setattr(
        service,
        "validate_task_lease",
        lambda session, task_id, worker_id, lease_version: lease_checks.append(
            (session, task_id, worker_id, lease_version)
        ),
    )

    def fake_check(frame, *, persist, session, before_persist):
        calls.append((frame.copy(), persist, session))
        before_persist()
        return {"total": len(frame), "passed": len(frame), "failed": 0}

    scopes = [(
        ["sh600000", "sz000001"],
        date(2020, 1, 1),
        date(2026, 12, 17),
    )]
    result = service._persist_market_quality_audit(
        77, "worker-77", 4, scopes, fake_check
    )

    assert result == {"total": 2, "passed": 2, "failed": 0}
    assert len(calls) == 2
    assert [call[0]["code"].iloc[0] for call in calls] == [
        "sh600000", "sz000001"
    ]
    assert all(call[1] is True and call[2] is fake_session for call in calls)
    assert fake_session.expunge_calls == 2
    assert lease_checks == [
        (fake_session, 77, "worker-77", 4),
        (fake_session, 77, "worker-77", 4),
    ]
    assert fake_session.closed


def test_find_circular_reference_reports_nested_cycle_path():
    shared = {"value": 1}
    payload = {"left": shared, "right": shared}
    assert service._find_circular_reference(payload) is None

    cyclic = {"stage_results": {}}
    cyclic["stage_results"]["daily_bars"] = cyclic
    path = service._find_circular_reference(cyclic)
    assert path == "$['stage_results']['daily_bars'] -> $"


def test_find_circular_reference_handles_list_cycles():
    cyclic = []
    cyclic.append({"child": cyclic})
    assert service._find_circular_reference(cyclic) == "$[0]['child'] -> $"


def test_event_append_rejects_non_json_payload_values():
    from ashare.data import market_refresh_events

    created = _create_parent()
    session = SessionLocal()
    try:
        with pytest.raises(TypeError):
            with session.begin():
                market_refresh_events.append_event(
                    session,
                    created["task_id"],
                    "parent_status",
                    {"status": "running", "unexpected": object()},
                )
        with session.begin():
            events = market_refresh_events.read_events(session, created["task_id"])
        assert len(events) == 1
    finally:
        session.close()
        _cleanup(created["task_id"])


def test_default_source_registration_is_fenced_by_parent_lease(monkeypatch):
    from ashare import source_manager

    calls = []

    class FakeSession:
        class Transaction:
            def __enter__(self):
                calls.append("begin")
            def __exit__(self, exc_type, exc, tb):
                calls.append(("end", exc_type))
                return False

        def begin(self):
            return self.Transaction()
        def close(self):
            calls.append("close")

    fake_session = FakeSession()
    monkeypatch.setattr(service, "SessionLocal", lambda: fake_session)
    monkeypatch.setattr(
        service,
        "validate_task_lease",
        lambda session, task_id, worker_id, lease_version: calls.append(
            ("lease", session, task_id, worker_id, lease_version)
        ),
    )
    monkeypatch.setattr(
        source_manager,
        "register_default_sources",
        lambda *, session: calls.append(("register", session)),
    )

    service._register_default_sources_with_lease(12, "worker-12", 3)

    assert calls[0] == "begin"
    assert calls[1] == ("lease", fake_session, 12, "worker-12", 3)
    assert calls[2] == ("register", fake_session)
    assert calls[-2:] == [("end", None), "close"]



def test_refresh_replay_skips_completed_quality_and_integrity_stages(monkeypatch):
    from ashare import source_manager
    from ashare.data import (
        data_quality_service,
        market_integrity_service,
        market_refresh_service,
    )

    calls = {"quality": 0, "integrity": 0, "daily": 0}
    stage_events = []

    def quality_check(*args, **kwargs):
        calls["quality"] += 1
        raise AssertionError("completed quality stage must not be rescanned")

    def integrity_check(*args, **kwargs):
        calls["integrity"] += 1
        raise AssertionError("completed integrity stage must not be rerun")

    monkeypatch.setattr(
        market_refresh_service,
        "_register_default_sources_with_lease",
        lambda *args: None,
    )
    def execute_daily_stage(*args, **kwargs):
        calls["daily"] += 1
        raise AssertionError("completed daily stage must not be rerun")

    monkeypatch.setattr(
        market_refresh_service, "_execute_daily_stage", execute_daily_stage
    )

    def record_stage(task_id, worker_id, lease_version, stage, event, payload):
        stage_events.append((stage, event))

    monkeypatch.setattr(market_refresh_service, "_record_stage", record_stage)
    monkeypatch.setattr(data_quality_service, "check_daily_bars", quality_check)
    monkeypatch.setattr(
        market_integrity_service, "check_daily_bar_integrity", integrity_check
    )

    state = {
        "options": {"include_current_trade_day": False},
        "plan": PLAN,
        "finished_stages": [
            "stock_basic",
            "trade_calendar",
            "daily_bars",
            "valuation_snapshot",
            "data_quality",
            "market_integrity",
        ],
        "plan": PLAN,
        "stage_results": {
            "stock_basic": {"industry_error": None},
            "trade_calendar": {"processed": 20},
            "daily_bars": {
                "planned_count": PLAN.get("planned_count", 1),
                "skipped_count": 0,
                "errors": [],
            },
            "valuation_snapshot": {"status": "completed"},
            "data_quality": {"total": 10, "passed": 9, "failed": 1},
            "market_integrity": {
                "groups_checked": 1,
                "results": [{
                    "total_count": 10,
                    "passed_count": 9,
                    "warning_count": 1,
                    "unverifiable_count": 0,
                }],
                "errors": [],
            },
        },
    }

    result = market_refresh_service._run_stages(
        42, "parent-worker", 1, state["options"], state=state
    )

    assert calls == {"quality": 0, "integrity": 0, "daily": 0}
    assert not any(
        stage in {"data_quality", "market_integrity"}
        for stage, _ in stage_events
    )
    assert "日线数据质量检查发现异常" in result["warnings"]
    assert "行情完整性检查存在 warning 或 unverifiable" in result["warnings"]
    assert result["status"] == "partial"


def test_safe_child_task_summary_redacts_error_payloads():
    summary = service._safe_child_task_summary({
        "task_id": 12,
        "status": "partial",
        "total_count": 100,
        "success_count": 90,
        "failed_count": 10,
        "error_messages": ["sensitive SQL", "private path"],
        "raw_provider_response": "secret",
    })

    assert summary == {
        "task_id": 12,
        "status": "partial",
        "total_count": 100,
        "success_count": 90,
        "failed_count": 10,
        "error_count": 2,
    }
    assert "sensitive SQL" not in repr(summary)
    assert "private path" not in repr(summary)
    assert "raw_provider_response" not in summary


def test_market_refresh_detail_redacts_error_messages(monkeypatch):
    from types import SimpleNamespace

    secret = "postgres://private-user:private-password@db.internal/stock"
    events = [{
        "event_type": "stage_failed",
        "payload": {
            "stage": "daily_bars",
            "error": secret,
            "result": {"errors": [{"group": 1, "message": secret}]},
        },
    }]

    class FakeSession:
        def get(self, model, task_id):
            return SimpleNamespace(
                id=task_id,
                task_type="market_refresh",
                status="failed",
                worker_id=None,
                lease_version=3,
                created_at=None,
                started_at=None,
                finished_at=None,
                error_message=secret,
            )
        def close(self):
            pass

    monkeypatch.setattr(service, "SessionLocal", lambda: FakeSession())
    monkeypatch.setattr(service, "iter_events", lambda session, task_id: iter(events))
    def rebuild_and_consume(values):
        list(values)
        return {
            "last_error": secret,
            "stage_status": {"daily_bars": "failed"},
            "stage_results": {
                "daily_bars": {"errors": [{"group": 1, "message": secret}]}
            },
        }

    monkeypatch.setattr(service, "rebuild_state", rebuild_and_consume)

    result = service.get_market_refresh_detail(9, event_limit=10)

    assert result["has_error"] is True
    assert result["error_message"] == "error details redacted"
    assert result["state"]["last_error"] is None
    assert result["events"][0]["payload"] == {
        "stage": "daily_bars",
        "result": {"errors": [{"group": 1, "has_error": True}]},
        "has_error": True,
    }
    assert result["state"]["stage_results"]["daily_bars"]["errors"] == [
        {"group": 1, "has_error": True}
    ]
    assert secret not in repr(result)


def test_market_refresh_stale_threshold_uses_shared_task_lease_constant():
    from ashare.data.task_lease import TASK_LEASE_STALE_SECONDS

    assert service.STALE_SECONDS == TASK_LEASE_STALE_SECONDS


def test_market_quality_audit_stops_when_parent_lease_is_lost(monkeypatch):
    class FakeSession:
        class Transaction:
            def __enter__(self):
                return None
            def __exit__(self, exc_type, exc, tb):
                return False
        def begin(self):
            return self.Transaction()
        def close(self):
            return None

    monkeypatch.setattr(service, "SessionLocal", FakeSession)
    monkeypatch.setattr(
        service,
        "_iter_market_quality_audit_batches",
        lambda scopes: iter([[{"code": "sh600000"}]]),
    )

    def lose_lease(*args):
        raise service.TaskLeaseLostError("lease lost")

    monkeypatch.setattr(service, "validate_task_lease", lose_lease)
    persisted = []

    def fake_check(frame, *, persist, session, before_persist):
        before_persist()
        persisted.append(True)

    with pytest.raises(service.TaskLeaseLostError, match="lease lost"):
        service._persist_market_quality_audit(
            13, "stale-worker", 2, [], fake_check
        )

    assert persisted == []

def test_daily_plan_options_fails_closed_when_trade_calendar_has_no_open_day(
    monkeypatch,
):
    from ashare.data import trade_calendar_service

    monkeypatch.setattr(service, "_today", lambda: date(2026, 12, 18))
    monkeypatch.setattr(
        trade_calendar_service, "previous_trade_day",
        lambda value, market, include_current: None,
    )

    with pytest.raises(RuntimeError, match="没有可用的最新交易日"):
        service._daily_plan_options({
            "mode": "incremental",
            "include_current_trade_day": True,
        })

def test_find_circular_reference_allows_shared_non_cyclic_values():
    shared = {"status": "completed"}
    value = {"first": shared, "second": shared}

    assert service._find_circular_reference(value) is None

def test_find_circular_reference_handles_nested_list_and_tuple_cycles():
    values = []
    nested = (values,)
    values.append(nested)

    assert service._find_circular_reference(values) is not None

def test_finalize_rejects_non_json_stage_payloads(monkeypatch):
    monkeypatch.setattr(service, "_register_default_sources_with_lease", lambda *args: None)
    monkeypatch.setattr(service, "_record_stage", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        service,
        "_execute_daily_stage",
        lambda *args, **kwargs: (
            {"groups": [], "planned_count": 1},
            {"unexpected": object()},
            [],
        ),
    )
    state = {
        "options": {"include_current_trade_day": False},
        "plan": {"groups": [], "planned_count": 1},
        "finished_stages": [
            "stock_basic",
            "trade_calendar",
            "valuation_snapshot",
            "data_quality",
            "market_integrity",
        ],
        "stage_results": {
            "stock_basic": {"industry_error": None},
            "trade_calendar": {"processed": 1},
            "valuation_snapshot": {"status": "completed"},
            "data_quality": {"total": 1, "passed": 1, "failed": 0},
            "market_integrity": {"groups_checked": 0, "results": [], "errors": []},
        },
    }

    resumed_state = {
        **state,
        "stage_results": {
            **state["stage_results"],
            "daily_bars": {"unexpected": object()},
        },
    }
    monkeypatch.setattr(
        service, "_load_parent_state", lambda task_id: resumed_state
    )

    with pytest.raises(ValueError, match="not JSON serializable"):
        service._run_stages(
            99, "worker-99", 1, state["options"], state=state
        )

def test_event_append_uses_latest_sequence_without_replaying_full_journal(monkeypatch):
    from ashare.data import market_refresh_events

    created = _create_parent()
    session = SessionLocal()
    try:
        monkeypatch.setattr(
            market_refresh_events,
            "read_events",
            lambda *_args: pytest.fail("append must not replay the full journal"),
        )
        with session.begin():
            event = market_refresh_events.append_event(
                session,
                created["task_id"],
                "parent_status",
                {"status": "running"},
            )
        assert event["sequence"] == 2
    finally:
        session.close()
        _cleanup(created["task_id"])


def test_failure_recording_ignores_last_completed_stage():
    from ashare.data.market_refresh_service import _active_stage_for_failure

    state = {
        "stage": "trade_calendar",
        "stage_status": {
            "stock_basic": "completed",
            "trade_calendar": "completed",
        },
    }

    assert _active_stage_for_failure(state) is None


def test_failure_recording_selects_only_running_stage():
    from ashare.data.market_refresh_service import _active_stage_for_failure

    state = {
        "stage": "daily_bars",
        "stage_status": {
            "trade_calendar": "completed",
            "daily_bars": "running",
        },
    }

    assert _active_stage_for_failure(state) == "daily_bars"
