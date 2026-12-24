from datetime import date
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from ashare.database import Base
from ashare.data import market_data_service as service


@pytest.fixture
def market_session_factory(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(service, "get_session", factory)
    yield factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_none_incremental_plan_bootstraps_latest_day_and_market_indices(
    market_session_factory, monkeypatch
):
    monkeypatch.setattr(
        service,
        "_resolve_codes",
        lambda **kwargs: [SimpleNamespace(code="sh600000")],
    )
    monkeypatch.setattr(
        service, "_configured_start_date", lambda: date(2020, 1, 1)
    )

    plan = service.plan_daily_bar_update(
        scope="all",
        mode="incremental",
        end_date="2026-12-22",
        adjust_type="none",
    )

    assert plan["adjust_type"] == "none"
    assert plan["total_count"] == 4
    assert plan["planned_count"] == 4
    assert plan["groups"][0]["start_date"] == "2026-12-22"
    assert plan["groups"][0]["codes"] == ["sh.600000"]
    index_groups = [group for group in plan["groups"] if group.get("kind") == "index"]
    assert len(index_groups) == 1
    assert index_groups[0]["start_date"] == "2026-12-22"
    assert index_groups[0]["codes"] == [
        "sh.000001", "sz.399001", "sz.399006",
    ]


def test_qfq_incremental_plan_keeps_existing_first_collection_semantics(
    market_session_factory, monkeypatch
):
    monkeypatch.setattr(
        service,
        "_resolve_codes",
        lambda **kwargs: [SimpleNamespace(code="sh600000")],
    )
    monkeypatch.setattr(
        service, "_configured_start_date", lambda: date(2020, 1, 1)
    )

    plan = service.plan_daily_bar_update(
        scope="all",
        mode="incremental",
        end_date="2026-12-22",
        adjust_type="qfq",
    )

    assert plan["adjust_type"] == "qfq"
    assert plan["total_count"] == 1
    assert plan["planned_count"] == 1
    assert plan["groups"][0]["start_date"] == "2020-01-01"
    assert all(group.get("kind") != "index" for group in plan["groups"])
