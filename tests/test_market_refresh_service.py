from datetime import date, timedelta

import pytest

from ashare.database import CollectLog, CollectTask, SessionLocal, now_shanghai_naive
from ashare.data import market_refresh_service as service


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
        (["sh600000"], date(2026, 12, 15), date(2026, 12, 17)),
        (["sz000001"], date(2026, 12, 1), date(2026, 12, 17)),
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



def test_market_quality_audit_persists_only_after_parent_lease_validation(
    monkeypatch,
):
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

    monkeypatch.setattr(service, "SessionLocal", FakeSession)
    monkeypatch.setattr(
        service, "validate_task_lease",
        lambda session, task_id, worker_id, lease_version:
            calls.append(("lease", task_id, worker_id, lease_version)),
    )

    def fake_check(frame, *, persist, session, before_persist):
        calls.append(("check", frame.copy(), persist, session))
        before_persist()
        calls.append("persist")
        return {"total": len(frame), "passed": len(frame), "failed": 0}

    rows = [{
        "code": "sh600000",
        "trade_date": date(2026, 12, 17),
        "close": 10.0,
    }]

    result = service._persist_market_quality_audit(
        12, "worker-12", 3, rows, fake_check
    )

    assert result == {"total": 1, "passed": 1, "failed": 0}
    assert calls[0] == "begin"
    assert calls[1][0] == "check"
    assert calls[2] == ("lease", 12, "worker-12", 3)
    assert calls[3] == "persist"
    assert calls[-2:] == [("end", None), "close"]
    assert rows[0]["close"] == 10.0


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

    def lose_lease(*args):
        raise service.TaskLeaseLostError("lease lost")

    monkeypatch.setattr(service, "validate_task_lease", lose_lease)
    persisted = []

    def fake_check(frame, *, persist, session, before_persist):
        before_persist()
        persisted.append(True)

    with pytest.raises(service.TaskLeaseLostError, match="lease lost"):
        service._persist_market_quality_audit(
            13, "stale-worker", 2, [{"code": "sh600000"}], fake_check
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


def test_default_source_registration_uses_parent_lease_transaction(monkeypatch):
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

    monkeypatch.setattr(service, "SessionLocal", FakeSession)
    monkeypatch.setattr(
        service, "validate_task_lease",
        lambda session, task_id, worker_id, lease_version:
            calls.append(("lease", task_id, worker_id, lease_version)),
    )

    from ashare import source_manager
    monkeypatch.setattr(
        source_manager, "register_default_sources",
        lambda *, session: calls.append(("register", session)),
    )

    service._register_default_sources_with_lease(12, "worker-12", 3)

    assert calls[0] == "begin"
    assert calls[1] == ("lease", 12, "worker-12", 3)
    assert calls[2][0] == "register"
    assert calls[2][1] is not None
    assert calls[-2:] == [("end", None), "close"]

def test_find_circular_reference_reports_actual_container_cycle():
    cyclic = {"stage_results": {}}
    cyclic["stage_results"]["self"] = cyclic

    path = service._find_circular_reference(cyclic)

    assert path is not None
    assert "self" in path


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

