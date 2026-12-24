from datetime import date

import pytest

from ashare.database import (
    CollectLog,
    CollectTask,
    CollectTaskItem,
    SessionLocal,
    now_shanghai_naive,
)
from ashare.data.market_refresh_events import (
    MarketRefreshEventError,
    append_event,
    read_events,
    rebuild_state,
)
from ashare.data import market_refresh_service as service
from ashare.data.market_refresh_service import _execute_daily_stage


OPTIONS = {
    "scope": "codes",
    "codes": ["sh.600000"],
    "mode": "history",
    "start_date": "2026-12-01",
    "active_only": True,
    "calendar_start_date": "2026-12-01",
    "calendar_end_date": "2026-12-17",
}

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
        "codes": ["sh.600000"],
        "count": 1,
    }],
    "skipped": [],
}


def _create_parent_and_state(child_status="completed", heartbeat=None):
    session = SessionLocal()
    try:
        parent = CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="running",
            total_count=7,
            worker_id="parent-worker",
            heartbeat_at=now_shanghai_naive(),
            lease_version=1,
        )
        session.add(parent)
        session.flush()
        append_event(session, parent.id, "created", {
            "options": OPTIONS,
            "worker_id": "parent-worker",
        })
        append_event(session, parent.id, "stage_started", {"stage": "daily_bars"})
        append_event(session, parent.id, "plan_created", {"plan": PLAN})

        child = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status=child_status,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 15),
            worker_id=("child-worker" if child_status in ("running", "resuming") else None),
            heartbeat_at=heartbeat,
            lease_version=1,
        )
        session.add(child)
        session.flush()
        session.add(CollectTaskItem(
            task_id=child.id,
            code="sh.600000",
            status=("completed" if child_status == "completed" else "failed"),
        ))
        append_event(session, parent.id, "child_task_created", {
            "child_task_id": child.id,
            "group_index": 1,
            "start_date": "2026-12-01",
            "end_date": "2026-12-15",
            "codes": ["sh.600000"],
        })
        session.commit()
        return parent.id, child.id
    finally:
        session.close()


def test_rebuild_state_tracks_latest_stage_status():
    session = SessionLocal()
    try:
        parent = CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="running",
            worker_id="parent-worker",
            heartbeat_at=now_shanghai_naive(),
            lease_version=1,
        )
        session.add(parent)
        session.flush()
        append_event(session, parent.id, "created", {"options": OPTIONS})
        append_event(session, parent.id, "stage_started", {"stage": "daily_bars"})
        append_event(session, parent.id, "stage_failed", {
            "stage": "daily_bars", "error": "temporary",
        })
        append_event(session, parent.id, "stage_started", {"stage": "daily_bars"})
        append_event(session, parent.id, "stage_finished", {
            "stage": "daily_bars", "result": {"ok": True},
        })
        state = rebuild_state(read_events(session, parent.id))
        assert state["stage_status"]["daily_bars"] == "completed"
        assert "daily_bars" in state["finished_stages"]
        assert state["last_error"] is None
    finally:
        session.rollback()
        session.close()


def test_rebuild_state_preserves_failed_daily_group_diagnostics():
    state = rebuild_state([
        {"event_type": "created", "payload": {"options": OPTIONS}},
        {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
        {
            "event_type": "stage_failed",
            "payload": {
                "stage": "daily_bars",
                "error": "1 个日线分组尚未完成",
                "result": {
                    "adjust_type": "none",
                    "errors": [{"group": 2, "status": "deferred"}],
                },
            },
        },
    ])

    assert state["stage_status"]["daily_bars"] == "failed"
    assert state["stage_results"]["daily_bars"]["adjust_type"] == "none"
    assert state["stage_results"]["daily_bars"]["errors"] == [
        {"group": 2, "status": "deferred"}
    ]


def test_restarting_daily_stage_invalidates_downstream_quality_and_integrity():
    events = [
        {"event_type": "created", "payload": {"options": OPTIONS}},
        {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
        {"event_type": "plan_created", "payload": {"plan": PLAN}},
        {
            "event_type": "stage_failed",
            "payload": {"stage": "daily_bars", "error": "temporary"},
        },
    ]
    for stage in ("data_quality", "market_integrity", "finalize"):
        events.extend([
            {"event_type": "stage_started", "payload": {"stage": stage}},
            {
                "event_type": "stage_finished",
                "payload": {"stage": stage, "result": {"status": "completed"}},
            },
        ])
    events.append({
        "event_type": "stage_started",
        "payload": {"stage": "daily_bars"},
    })

    state = rebuild_state(events)

    assert "daily_bars" not in state["finished_stages"]
    assert "data_quality" not in state["finished_stages"]
    assert "market_integrity" not in state["finished_stages"]
    assert "finalize" not in state["finished_stages"]
    assert "data_quality" not in state["stage_results"]
    assert "market_integrity" not in state["stage_results"]


def test_rebuild_state_rejects_child_group_plan_mismatch():
    session = SessionLocal()
    try:
        parent = CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="running",
            worker_id="parent-worker",
            heartbeat_at=now_shanghai_naive(),
            lease_version=1,
        )
        session.add(parent)
        session.flush()
        append_event(session, parent.id, "created", {"options": OPTIONS})
        append_event(session, parent.id, "stage_started", {"stage": "daily_bars"})
        append_event(session, parent.id, "plan_created", {"plan": PLAN})
        append_event(session, parent.id, "child_task_created", {
            "child_task_id": 123,
            "group_index": 1,
            "start_date": "2026-12-02",
            "end_date": "2026-12-15",
            "codes": ["sh.600000"],
        })
        with pytest.raises(MarketRefreshEventError):
            rebuild_state(read_events(session, parent.id))
    finally:
        session.rollback()
        session.close()


def test_rebuild_state_rejects_duplicate_child_group():
    session = SessionLocal()
    try:
        parent = CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="running",
            worker_id="parent-worker",
            lease_version=1,
        )
        session.add(parent)
        session.flush()
        append_event(session, parent.id, "created", {"options": OPTIONS})
        append_event(session, parent.id, "stage_started", {"stage": "daily_bars"})
        append_event(session, parent.id, "plan_created", {"plan": PLAN})
        for child_id in (123, 124):
            append_event(session, parent.id, "child_task_created", {
                "child_task_id": child_id,
                "group_index": 1,
                "start_date": "2026-12-01",
                "end_date": "2026-12-15",
                "codes": ["sh.600000"],
            })
        with pytest.raises(MarketRefreshEventError, match="分组重复"):
            rebuild_state(read_events(session, parent.id))
    finally:
        session.rollback()
        session.close()


def test_daily_stage_propagates_parent_lease_loss_from_child_creation(monkeypatch):
    from ashare.data.task_lease import TaskLeaseLostError

    session = SessionLocal()
    try:
        parent = CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="running",
            worker_id="parent-worker",
            heartbeat_at=now_shanghai_naive(),
            lease_version=1,
        )
        session.add(parent)
        session.flush()
        append_event(session, parent.id, "created", {
            "options": OPTIONS,
            "worker_id": "parent-worker",
        })
        parent_id = parent.id
        state = rebuild_state(read_events(session, parent_id))
        session.commit()
    finally:
        session.close()

    def lose_parent_lease(**kwargs):
        raise TaskLeaseLostError("parent lease was taken over")

    monkeypatch.setattr("ashare.source_manager.is_source_available", lambda source: True)
    with pytest.raises(TaskLeaseLostError, match="taken over"):
        _execute_daily_stage(
            parent_id,
            "parent-worker",
            1,
            OPTIONS,
            state,
            lambda **kwargs: PLAN,
            lose_parent_lease,
        )


def test_daily_stage_reuses_completed_child_without_creating_duplicate():
    parent_id, child_id = _create_parent_and_state()
    session = SessionLocal()
    try:
        state = rebuild_state(read_events(session, parent_id))
    finally:
        session.close()

    def unexpected_plan(**kwargs):
        raise AssertionError("persisted plan must be reused")

    def unexpected_collect(**kwargs):
        raise AssertionError("existing child must not be recreated")

    plan, result, errors = _execute_daily_stage(
        parent_id,
        "parent-worker",
        1,
        OPTIONS,
        state,
        unexpected_plan,
        unexpected_collect,
    )
    assert plan == PLAN
    assert errors == []
    assert result["child_task_count"] == 1
    assert result["child_results"][0] == {
        "task_id": child_id,
        "status": "completed",
        "reused": True,
    }


def test_daily_stage_stops_before_child_work_after_parent_lease_loss(monkeypatch):
    from ashare.data.task_lease import TaskLeaseLostError
    from ashare.data import market_refresh_service

    parent_id, child_id = _create_parent_and_state(child_status="failed")
    session = SessionLocal()
    try:
        state = rebuild_state(read_events(session, parent_id))
    finally:
        session.close()

    resumed = []

    def lost_lease(*args, **kwargs):
        raise TaskLeaseLostError("parent lease was taken over")

    def unexpected_resume(task_id):
        resumed.append(task_id)
        raise AssertionError("child must not resume after parent lease loss")

    monkeypatch.setattr(market_refresh_service, "validate_task_lease", lost_lease)
    monkeypatch.setattr("ashare.source_manager.is_source_available", lambda source: True)
    monkeypatch.setattr(
        "ashare.data.collection_service.resume_collect_task",
        unexpected_resume,
    )

    with pytest.raises(TaskLeaseLostError, match="taken over"):
        _execute_daily_stage(
            parent_id,
            "parent-worker",
            1,
            OPTIONS,
            state,
            lambda **kwargs: (_ for _ in ()).throw(
                AssertionError("persisted plan must be reused")
            ),
            lambda **kwargs: (_ for _ in ()).throw(
                AssertionError("existing child must not be recreated")
            ),
        )

    assert resumed == []


def test_daily_stage_stops_after_resumed_child_if_parent_lease_was_lost(monkeypatch):
    from ashare.data.task_lease import TaskLeaseLostError
    from ashare.data import market_refresh_service

    parent_id, child_id = _create_parent_and_state(child_status="failed")
    session = SessionLocal()
    try:
        state = rebuild_state(read_events(session, parent_id))
    finally:
        session.close()

    validation_calls = []
    resumed = []

    def lose_lease_after_child_resume(*args, **kwargs):
        validation_calls.append(True)
        if len(validation_calls) == 3:
            raise TaskLeaseLostError("parent lease was taken over")

    def fake_resume(task_id):
        resumed.append(task_id)
        return {"task_id": task_id, "status": "completed"}

    monkeypatch.setattr(
        market_refresh_service,
        "validate_task_lease",
        lose_lease_after_child_resume,
    )
    monkeypatch.setattr("ashare.source_manager.is_source_available", lambda source: True)
    monkeypatch.setattr(
        "ashare.data.collection_service.resume_collect_task",
        fake_resume,
    )

    with pytest.raises(TaskLeaseLostError, match="taken over"):
        _execute_daily_stage(
            parent_id,
            "parent-worker",
            1,
            OPTIONS,
            state,
            lambda **kwargs: (_ for _ in ()).throw(
                AssertionError("persisted plan must be reused")
            ),
            lambda **kwargs: (_ for _ in ()).throw(
                AssertionError("existing child must not be recreated")
            ),
        )

    assert resumed == [child_id]
    assert len(validation_calls) == 3


def test_daily_stage_resumes_failed_child_using_original_id(monkeypatch):
    parent_id, child_id = _create_parent_and_state(child_status="failed")
    session = SessionLocal()
    try:
        state = rebuild_state(read_events(session, parent_id))
    finally:
        session.close()

    resumed = []

    def fake_resume(task_id):
        resumed.append(task_id)
        return {"task_id": task_id, "status": "completed"}

    monkeypatch.setattr(
        "ashare.data.collection_service.resume_collect_task",
        fake_resume,
    )
    monkeypatch.setattr("ashare.source_manager.is_source_available", lambda source: True)

    plan, result, errors = _execute_daily_stage(
        parent_id,
        "parent-worker",
        1,
        OPTIONS,
        state,
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("persisted plan must be reused")
        ),
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("existing child must not be recreated")
        ),
    )
    assert resumed == [child_id]
    assert errors == []
    assert result["child_results"][0]["task_id"] == child_id


def test_failed_and_partial_child_tasks_can_be_claimed_for_retry():
    from ashare.data.collection_service import _claim_resume_task

    for initial_status in ("failed", "partial"):
        session = SessionLocal()
        try:
            task = CollectTask(
                task_type="daily_bars",
                source="baostock",
                status=initial_status,
                lease_version=1,
            )
            session.add(task)
            session.commit()
            task_id = task.id
        finally:
            session.close()

        assert _claim_resume_task(
            task_id, worker_id=f"retry-{initial_status}"
        ) is True

        session = SessionLocal()
        try:
            task = session.get(CollectTask, task_id)
            assert task.status == "resuming"
            assert task.worker_id == f"retry-{initial_status}"
            assert task.lease_version == 2
            session.delete(task)
            session.commit()
        finally:
            session.close()


def test_daily_stage_refuses_to_race_an_active_child():
    parent_id, child_id = _create_parent_and_state(
        child_status="running",
        heartbeat=now_shanghai_naive(),
    )
    session = SessionLocal()
    try:
        state = rebuild_state(read_events(session, parent_id))
    finally:
        session.close()

    def unexpected_plan(**kwargs):
        raise AssertionError("persisted plan must be reused")

    def unexpected_collect(**kwargs):
        raise AssertionError("existing child must not be recreated")

    with pytest.raises(RuntimeError, match="活动执行器"):
        _execute_daily_stage(
            parent_id,
            "parent-worker",
            1,
            OPTIONS,
            state,
            unexpected_plan,
            unexpected_collect,
        )


def test_event_rebuild_rejects_boolean_child_ids_and_group_indexes():
    for payload in (
        {
            "child_task_id": True,
            "group_index": 1,
            "start_date": "2026-12-01",
            "end_date": "2026-12-15",
            "codes": ["sh.600000"],
        },
        {
            "child_task_id": 123,
            "group_index": True,
            "start_date": "2026-12-01",
            "end_date": "2026-12-15",
            "codes": ["sh.600000"],
        },
    ):
        with pytest.raises(MarketRefreshEventError):
            rebuild_state([
                {"event_type": "created", "payload": {"options": OPTIONS}},
                {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
                {"event_type": "plan_created", "payload": {"plan": PLAN}},
                {"event_type": "child_task_created", "payload": payload},
            ])


def test_event_rebuild_rejects_unknown_event_types():
    with pytest.raises(MarketRefreshEventError, match="事件类型未知"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "unrecognized_event", "payload": {}},
        ])


def test_event_rebuild_rejects_invalid_plan_dates():
    invalid_plan = {
        **PLAN,
        "groups": [{
            **PLAN["groups"][0],
            "start_date": "not-a-date",
        }],
    }
    with pytest.raises(MarketRefreshEventError, match="分组日期无效"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "plan_created", "payload": {"plan": invalid_plan}},
        ])


def test_event_rebuild_rejects_stage_completion_without_start():
    with pytest.raises(MarketRefreshEventError, match="未启动"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_finished", "payload": {
                "stage": "daily_bars", "result": {"ok": True},
            }},
        ])


def test_event_rebuild_rejects_duplicate_active_stage_start():
    with pytest.raises(MarketRefreshEventError, match="再次启动"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
        ])


def test_event_rebuild_requires_plan_before_child_creation_and_only_once():
    with pytest.raises(MarketRefreshEventError, match="必须先持久化计划"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "child_task_created", "payload": {
                "child_task_id": 123, "group_index": 1,
                "start_date": "2026-12-01", "end_date": "2026-12-15",
                "codes": ["sh.600000"],
            }},
        ])
    with pytest.raises(MarketRefreshEventError, match="计划事件重复"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "plan_created", "payload": {"plan": PLAN}},
            {"event_type": "plan_created", "payload": {"plan": PLAN}},
        ])


def test_event_rebuild_rejects_non_dict_stage_result():
    with pytest.raises(MarketRefreshEventError, match="有效 result"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_finished", "payload": {
                "stage": "daily_bars",
                "result": [],
            }},
        ])


def test_append_event_rejects_non_dict_payload():
    session = SessionLocal()
    try:
        with pytest.raises(ValueError, match="payload"):
            append_event(session, 1, "created", ["not", "a", "dict"])
    finally:
        session.rollback()
        session.close()


def test_event_rebuild_requires_created_event_first():
    with pytest.raises(MarketRefreshEventError, match="以 created 事件开始"):
        rebuild_state([
            {"event_type": "parent_status", "payload": {"status": "running"}},
            {"event_type": "created", "payload": {"options": OPTIONS}},
        ])



def test_rebuild_state_accepts_and_tracks_valuation_snapshot_stage():
    session = SessionLocal()
    try:
        parent = CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="running",
            worker_id="parent-worker",
            lease_version=1,
        )
        session.add(parent)
        session.flush()
        append_event(session, parent.id, "created", {"options": OPTIONS})
        append_event(session, parent.id, "stage_started", {
            "stage": "valuation_snapshot",
        })
        append_event(session, parent.id, "stage_finished", {
            "stage": "valuation_snapshot",
            "result": {
                "status": "completed",
                "trade_date": "2026-12-16",
                "processed": 5000,
            },
        })
        state = rebuild_state(read_events(session, parent.id))
        assert state["stage_status"]["valuation_snapshot"] == "completed"
        assert "valuation_snapshot" in state["finished_stages"]
        assert state["stage_results"]["valuation_snapshot"]["processed"] == 5000
    finally:
        session.rollback()
        session.close()


@pytest.mark.parametrize("created_at", [
    "not-a-timestamp",
    "2026-12-17T10:00:00",
    "",
    None,
])
def test_event_decode_rejects_invalid_or_timezone_naive_timestamps(created_at):
    from ashare.data.market_refresh_events import _decode

    event = {
        "event_schema_version": 1,
        "sequence": 1,
        "event_type": "created",
        "created_at": created_at,
        "payload": {"options": OPTIONS},
    }
    assert _decode(__import__("json").dumps(event)) is None


def test_event_decode_accepts_utc_timestamp():
    import json
    from ashare.data.market_refresh_events import _decode

    event = {
        "event_schema_version": 1,
        "sequence": 1,
        "event_type": "created",
        "created_at": "2026-12-17T10:00:00+00:00",
        "payload": {"options": OPTIONS},
    }
    assert _decode(json.dumps(event))["sequence"] == 1


@pytest.mark.parametrize(
    "codes",
    [
        ["sh.600000", "sh.600000"],
        ["sh.600000", " sh.600001"],
    ],
)
def test_event_rebuild_rejects_duplicate_or_noncanonical_plan_codes(codes):
    invalid_plan = {
        **PLAN,
        "groups": [{**PLAN["groups"][0], "codes": codes}],
    }
    with pytest.raises(MarketRefreshEventError, match="分组格式无效"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "plan_created", "payload": {"plan": invalid_plan}},
        ])


@pytest.mark.parametrize(
    "start_date",
    ["20261201", "2026-12-1"],
)
def test_event_rebuild_rejects_noncanonical_plan_dates(start_date):
    invalid_plan = {
        **PLAN,
        "groups": [{**PLAN["groups"][0], "start_date": start_date}],
    }
    with pytest.raises(MarketRefreshEventError, match="标准 ISO"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "plan_created", "payload": {"plan": invalid_plan}},
        ])


def test_event_rebuild_rejects_noncanonical_child_link_dates():
    with pytest.raises(MarketRefreshEventError, match="标准 ISO"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "plan_created", "payload": {"plan": PLAN}},
            {"event_type": "child_task_created", "payload": {
                "child_task_id": 123,
                "group_index": 1,
                "start_date": "20261201",
                "end_date": "2026-12-15",
                "codes": ["sh.600000"],
            }},
        ])


@pytest.mark.parametrize(
    "status", ["completed", "partial", "failed", "interrupted"]
)
def test_event_rebuild_rejects_terminal_parent_status_with_active_stage(status):
    with pytest.raises(MarketRefreshEventError, match="未结束阶段"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "parent_status", "payload": {"status": status}},
        ])


def test_event_rebuild_accepts_terminal_parent_status_after_stage_failure():
    state = rebuild_state([
        {"event_type": "created", "payload": {"options": OPTIONS}},
        {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
        {"event_type": "stage_failed", "payload": {
            "stage": "daily_bars", "error": "provider unavailable",
        }},
        {"event_type": "parent_status", "payload": {"status": "failed"}},
    ])
    assert state["status"] == "failed"
    assert state["stage_status"]["daily_bars"] == "failed"


def test_event_rebuild_rejects_events_after_parent_completed():
    with pytest.raises(MarketRefreshEventError, match="不可继续追加"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "parent_status", "payload": {"status": "completed"}},
            {"event_type": "parent_status", "payload": {"status": "running"}},
        ])


def test_event_rebuild_rejects_new_stage_after_parent_completed():
    with pytest.raises(MarketRefreshEventError, match="不可继续追加"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "parent_status", "payload": {"status": "completed"}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
        ])


def test_event_rebuild_allows_resume_after_failed_parent_status():
    state = rebuild_state([
        {"event_type": "created", "payload": {"options": OPTIONS}},
        {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
        {"event_type": "stage_failed", "payload": {
            "stage": "daily_bars", "error": "temporary provider failure",
        }},
        {"event_type": "parent_status", "payload": {"status": "failed"}},
        {"event_type": "parent_status", "payload": {"status": "resuming"}},
        {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
    ])
    assert state["status"] == "running"
    assert state["stage_status"]["daily_bars"] == "running"


@pytest.mark.parametrize(
    "link",
    [
        {
            "child_task_id": 125, "group_index": 1,
            "start_date": "2026-12-01", "end_date": "2026-12-15",
            "codes": ["sh.600001"],
        },
        {
            "child_task_id": 126, "group_index": 2,
            "start_date": "2026-12-01", "end_date": "2026-12-15",
            "codes": ["sh.600000"],
        },
    ],
)
def test_event_rebuild_rejects_child_links_not_matching_plan_group(link):
    with pytest.raises(MarketRefreshEventError, match="持久化计划"):
        rebuild_state([
            {"event_type": "created", "payload": {"options": OPTIONS}},
            {"event_type": "stage_started", "payload": {"stage": "daily_bars"}},
            {"event_type": "plan_created", "payload": {"plan": PLAN}},
            {"event_type": "child_task_created", "payload": link},
        ])


def test_safe_child_task_summary_redacts_provider_error_messages():
    from ashare.data.market_refresh_service import _safe_child_task_summary

    result = _safe_child_task_summary({
        "task_id": 123,
        "status": "partial",
        "total_count": 10,
        "success_count": 8,
        "failed_count": 2,
        "error_messages": [
            "provider response included private endpoint details",
            "database path /private/data/ashare.db",
        ],
    })

    assert result == {
        "task_id": 123,
        "status": "partial",
        "total_count": 10,
        "success_count": 8,
        "failed_count": 2,
        "error_count": 2,
    }
    assert "private" not in repr(result)


def test_market_refresh_detail_redacts_raw_error_messages():
    from ashare.data.market_refresh_service import get_market_refresh_detail

    secret = "provider token=private /srv/stock/ashare.db SQL payload"
    session = SessionLocal()
    try:
        parent = CollectTask(
            task_type="market_refresh",
            source="baostock",
            status="partial",
            error_message=secret,
            lease_version=1,
        )
        session.add(parent)
        session.flush()
        append_event(session, parent.id, "created", {"options": OPTIONS})
        append_event(session, parent.id, "stage_started", {"stage": "daily_bars"})
        append_event(session, parent.id, "stage_failed", {
            "stage": "daily_bars",
            "error": secret,
        })
        append_event(session, parent.id, "parent_status", {"status": "partial"})
        task_id = parent.id
        session.commit()
    finally:
        session.close()

    detail = get_market_refresh_detail(task_id)
    assert detail["has_error"] is True
    assert detail["state"]["last_error"] is None
    assert all("error_message" not in event for event in detail["events"])
    assert detail["events"][-2]["payload"]["has_error"] is True
    assert secret not in repr(detail)


def test_child_task_detail_redacts_raw_error_message():
    from ashare.data.collection_service import get_task_detail

    secret = "provider token=private /srv/stock/ashare.db SQL payload"
    session = SessionLocal()
    try:
        task = CollectTask(
            task_type="daily_bars",
            source="baostock",
            status="failed",
            error_message=secret,
        )
        session.add(task)
        session.flush()
        session.add(CollectLog(
            task_id=task.id,
            level="ERROR",
            source="baostock",
            code="sh.600000",
            message=secret,
        ))
        session.commit()
        task_id = task.id
    finally:
        session.close()

    detail = get_task_detail(task_id)
    assert detail["task"]["has_error"] is True
    assert detail["task"]["error_message"] == "error details redacted"
    assert detail["logs"][0]["message"] == "log details redacted"
    assert detail["logs"][0]["has_error_details"] is True
    assert secret not in repr(detail)

def test_refresh_replay_skips_completed_quality_and_integrity_stages(monkeypatch):
    from ashare import source_manager
    from ashare.data import (
        data_quality_service,
        market_integrity_service,
        market_refresh_service,
    )

    calls = {"quality": 0, "integrity": 0}
    stage_events = []

    def quality_check(*args, **kwargs):
        calls["quality"] += 1
        raise AssertionError("completed quality stage must not be rescanned")

    def integrity_check(*args, **kwargs):
        calls["integrity"] += 1
        raise AssertionError("completed integrity stage must not be rerun")

    monkeypatch.setattr(
        market_refresh_service, "_register_default_sources_with_lease",
        lambda *args: None,
    )
    monkeypatch.setattr(
        market_refresh_service, "_assert_parent_lease", lambda *args: None
    )
    monkeypatch.setattr(
        market_refresh_service,
        "_execute_daily_stage",
        lambda *args, **kwargs: (PLAN, {"status": "completed"}, []),
    )
    def record_stage(task_id, worker_id, lease_version, stage, event, payload):
        stage_events.append((stage, event))

    monkeypatch.setattr(
        market_refresh_service, "_record_stage", record_stage
    )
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
        "stage_results": {
            "stock_basic": {"industry_error": None},
            "trade_calendar": {"processed": 20},
            "daily_bars": {"status": "completed", "errors": []},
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

    assert calls == {"quality": 0, "integrity": 0}
    assert not any(stage in {"data_quality", "market_integrity"} for stage, _ in stage_events)
    assert "日线数据质量检查发现异常" in result["warnings"]
    assert "行情完整性检查存在 warning 或 unverifiable" in result["warnings"]
    assert result["status"] == "partial"



def test_refresh_replay_only_reruns_incomplete_integrity_stage(monkeypatch):
    from ashare import source_manager
    from ashare.data import data_quality_service, market_integrity_service, market_refresh_service

    calls = {"quality": 0, "integrity": 0}
    monkeypatch.setattr(
        market_refresh_service, "_register_default_sources_with_lease",
        lambda *args: None,
    )
    monkeypatch.setattr(market_refresh_service, "_assert_parent_lease", lambda *args: None)
    monkeypatch.setattr(market_refresh_service, "_execute_daily_stage", lambda *args, **kwargs: (PLAN, {"status": "completed"}, []))
    monkeypatch.setattr(market_refresh_service, "_record_stage", lambda *args, **kwargs: None)

    def quality_check(*args, **kwargs):
        calls["quality"] += 1
        raise AssertionError("completed quality stage must remain skipped")

    def integrity_check(*args, **kwargs):
        calls["integrity"] += 1
        return {"total_count": 10, "passed_count": 10, "warning_count": 0, "unverifiable_count": 0, "groups_checked": 1, "results": [{"total_count": 10, "passed_count": 10, "warning_count": 0, "unverifiable_count": 0}], "errors": []}

    monkeypatch.setattr(data_quality_service, "check_daily_bars", quality_check)
    monkeypatch.setattr(market_integrity_service, "check_daily_bar_integrity", integrity_check)
    state = {
        "options": {"include_current_trade_day": False},
        "plan": PLAN,
        "finished_stages": ["stock_basic", "trade_calendar", "daily_bars", "valuation_snapshot", "data_quality"],
        "stage_results": {
            "stock_basic": {"industry_error": None},
            "trade_calendar": {"processed": 20},
            "daily_bars": {"status": "completed", "errors": []},
            "valuation_snapshot": {"status": "completed"},
            "data_quality": {"total": 10, "passed": 10, "failed": 0},
        },
    }
    result = market_refresh_service._run_stages(43, "parent-worker", 1, state["options"], state=state)
    assert calls == {"quality": 0, "integrity": 1}
    assert result["warnings"] == [], result["warnings"]
    assert result["status"] == "completed", result["warnings"]


def test_resume_reconstructs_warnings_from_failed_completed_stages():
    warnings = []
    service._append_resumed_stage_warnings(
        {
            "stock_basic": {
                "industry_error": "RuntimeError",
            },
            "valuation_snapshot": {
                "status": "failed",
                "error": "RuntimeError",
            },
        },
        warnings,
    )

    assert warnings == [
        "行业分类刷新失败：RuntimeError",
        "全市场估值与历史 ST 快照采集失败",
    ]


def test_resume_does_not_add_warnings_for_successful_completed_stages():
    warnings = []
    service._append_resumed_stage_warnings(
        {
            "stock_basic": {"industry_error": None},
            "valuation_snapshot": {"status": "completed"},
        },
        warnings,
    )

    assert warnings == []
