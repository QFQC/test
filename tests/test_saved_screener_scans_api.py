from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ashare.data import stock_screener_api


@pytest.fixture
def saved_scan_store(monkeypatch):
    engine = create_engine("sqlite://")
    factory = sessionmaker(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE app_users (id VARCHAR(64) PRIMARY KEY)"))
        connection.execute(text("""
            CREATE TABLE stock_saved_scans (
                id CHAR(36) PRIMARY KEY,
                owner_id VARCHAR(64) NOT NULL,
                name VARCHAR(100) NOT NULL,
                criteria_json TEXT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
        """))
        connection.execute(text("INSERT INTO app_users(id) VALUES ('owner-a'),('owner-b')"))
    monkeypatch.setattr(stock_screener_api, "SessionLocal", factory)
    monkeypatch.setattr(stock_screener_api, "now_shanghai_naive",
                        lambda: datetime(2026, 12, 22, 10, 0, 0))
    yield engine
    engine.dispose()


def _saved_scan_endpoints():
    router = stock_screener_api.build_router(lambda: {"id": "owner-a", "role": "user"})
    return {(route.path, method): route.endpoint
            for route in router.routes for method in (route.methods or set())}


def test_saved_screener_scans_are_owner_scoped_and_mutable(saved_scan_store):
    from ashare.data.stock_screener_api import SavedScanPayload

    endpoints = _saved_scan_endpoints()
    create = endpoints[("/api/v1/research/screener/saved", "POST")]
    payload = SavedScanPayload(
        name="低估值银行",
        criteria={"source": "baostock", "adjust_type": "qfq",
                  "logic": "and", "min_pb": 1.2, "exclude_st": True},
    )
    created = create(payload, user={"id": "owner-a"})
    assert created["name"] == "低估值银行"
    assert created["criteria"]["min_pb"] == 1.2

    list_scans = endpoints[("/api/v1/research/screener/saved", "GET")]
    assert len(list_scans(user={"id": "owner-a"})["items"]) == 1
    assert list_scans(user={"id": "owner-b"})["items"] == []

    update = endpoints[("/api/v1/research/screener/saved/{scan_id}", "PATCH")]
    updated = update(
        created["id"],
        SavedScanPayload(name="银行股（更新）",
                         criteria={"logic": "or", "max_debt_ratio": 55}),
        user={"id": "owner-a"},
    )
    assert updated["criteria"] == {"logic": "or", "max_debt_ratio": 55}

    delete = endpoints[("/api/v1/research/screener/saved/{scan_id}", "DELETE")]
    assert delete(created["id"], user={"id": "owner-a"})["deleted"] is True
    assert list_scans(user={"id": "owner-a"})["items"] == []


def test_saved_screener_scans_reject_invalid_payloads_and_cross_owner_access(saved_scan_store):
    from ashare.data.stock_screener_api import SavedScanPayload

    endpoints = _saved_scan_endpoints()
    create = endpoints[("/api/v1/research/screener/saved", "POST")]
    with pytest.raises(HTTPException) as unknown:
        create(SavedScanPayload(name="bad", criteria={"sql": "DROP TABLE"}), user={"id": "owner-a"})
    assert unknown.value.status_code == 422
    with pytest.raises(HTTPException) as invalid_logic:
        create(SavedScanPayload(name="bad logic", criteria={"logic": "xor"}),
               user={"id": "owner-a"})
    assert invalid_logic.value.status_code == 422
    with pytest.raises(HTTPException) as invalid_range:
        create(SavedScanPayload(name="bad range", criteria={"min_price": 20, "max_price": 10}),
               user={"id": "owner-a"})
    assert invalid_range.value.status_code == 422

    created = create(SavedScanPayload(name="private", criteria={}), user={"id": "owner-a"})
    get_list = endpoints[("/api/v1/research/screener/saved", "GET")]
    delete = endpoints[("/api/v1/research/screener/saved/{scan_id}", "DELETE")]
    with pytest.raises(HTTPException) as forbidden:
        delete(created["id"], user={"id": "owner-b"})
    assert forbidden.value.status_code == 404


def test_saved_screener_scans_require_authenticated_owner(saved_scan_store):
    endpoints = _saved_scan_endpoints()
    list_scans = endpoints[("/api/v1/research/screener/saved", "GET")]
    with pytest.raises(HTTPException) as unauthorized:
        list_scans(user=None)
    assert unauthorized.value.status_code == 401
