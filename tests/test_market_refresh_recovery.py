from datetime import date

import pytest

from ashare.database import (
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
            total_count=6,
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


def test_rebuild_state_rejects_child_group_plan_mismatch():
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
