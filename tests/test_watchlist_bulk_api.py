from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, Stock
from ashare import web


def _bulk_endpoint():
    return next(
        route.endpoint for route in web.app.routes
        if route.path == "/api/v1/watchlists/{watchlist_id}/stocks/batch"
    )


def _store(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[Stock.__table__])
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE user_watchlists (
                id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL
            )
        """))
        conn.execute(text("""
            CREATE TABLE user_watchlist_stocks (
                id INTEGER PRIMARY KEY, watchlist_id INTEGER NOT NULL,
                stock_code TEXT NOT NULL, created_at DATETIME,
                UNIQUE(watchlist_id, stock_code)
            )
        """))
        conn.execute(text("INSERT INTO user_watchlists(id,user_id,name) VALUES (1,'u1','mine')"))
        conn.execute(text("INSERT INTO user_watchlists(id,user_id,name) VALUES (2,'u2','other')"))
        conn.execute(text(
            "INSERT INTO user_watchlist_stocks(id,watchlist_id,stock_code) "
            "VALUES (1,1,'sh600000')"
        ))
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(web, "SessionLocal", factory)
    session = factory()
    session.add_all([
        Stock(code="sh600000", name="A", market="SH", industry="bank", listing_status="listed"),
        Stock(code="sh600001", name="B", market="SH", industry="bank", listing_status="listed"),
        Stock(code="sz000001", name="C", market="SZ", industry="bank", listing_status="listed"),
    ])
    session.commit()
    session.close()
    return engine, factory


def test_watchlist_bulk_add_is_idempotent_and_deduplicates(monkeypatch):
    engine, factory = _store(monkeypatch)
    try:
        payload = web.WatchlistBulkStockRequest(
            operation="add", codes=["600001", "sh600001", "000001"]
        )
        result = _bulk_endpoint()(watchlist_id=1, payload=payload, user={"id": "u1"})
        assert result["changed"] == ["sh600001", "sz000001"]
        assert result["unchanged"] == []
        again = _bulk_endpoint()(watchlist_id=1, payload=payload, user={"id": "u1"})
        assert again["changed"] == []
        assert again["unchanged"] == ["sh600001", "sz000001"]
        session = factory()
        rows = session.execute(text(
            "SELECT stock_code FROM user_watchlist_stocks "
            "WHERE watchlist_id=1 ORDER BY stock_code"
        )).scalars().all()
        session.close()
        assert rows == ["sh600000", "sh600001", "sz000001"]
    finally:
        engine.dispose()


def test_watchlist_bulk_add_validates_all_codes_before_writing(monkeypatch):
    engine, factory = _store(monkeypatch)
    try:
        payload = web.WatchlistBulkStockRequest(
            operation="add", codes=["600001", "999999"]
        )
        with pytest.raises(HTTPException) as exc:
            _bulk_endpoint()(watchlist_id=1, payload=payload, user={"id": "u1"})
        assert exc.value.status_code == 404
        session = factory()
        rows = session.execute(text(
            "SELECT stock_code FROM user_watchlist_stocks WHERE watchlist_id=1"
        )).scalars().all()
        session.close()
        assert rows == ["sh600000"]
    finally:
        engine.dispose()


def test_watchlist_bulk_remove_is_idempotent(monkeypatch):
    engine, factory = _store(monkeypatch)
    try:
        payload = web.WatchlistBulkStockRequest(
            operation="remove", codes=["600000", "600001"]
        )
        result = _bulk_endpoint()(watchlist_id=1, payload=payload, user={"id": "u1"})
        assert result["changed"] == ["sh600000"]
        assert result["unchanged"] == ["sh600001"]
        again = _bulk_endpoint()(watchlist_id=1, payload=payload, user={"id": "u1"})
        assert again["changed"] == []
        assert again["unchanged"] == ["sh600000", "sh600001"]
    finally:
        engine.dispose()


def test_watchlist_bulk_operation_rejects_other_users_list(monkeypatch):
    engine, _ = _store(monkeypatch)
    try:
        payload = web.WatchlistBulkStockRequest(operation="remove", codes=["600000"])
        with pytest.raises(HTTPException) as exc:
            _bulk_endpoint()(watchlist_id=2, payload=payload, user={"id": "u1"})
        assert exc.value.status_code == 404
    finally:
        engine.dispose()


import pytest


def _list_endpoint(path, method):
    return next(
        route.endpoint for route in web.app.routes
        if route.path == path and method in route.methods
    )


def test_watchlist_rename_is_owner_scoped(monkeypatch):
    engine, factory = _store(monkeypatch)
    try:
        endpoint = _list_endpoint("/api/v1/watchlists/{watchlist_id}", "PUT")
        payload = web.WatchlistCreateRequest(name="  新名称  ")
        result = endpoint(watchlist_id=1, payload=payload, user={"id": "u1"})
        assert result["name"] == "新名称"
        session = factory()
        name = session.execute(text(
            "SELECT name FROM user_watchlists WHERE id=1"
        )).scalar_one()
        session.close()
        assert name == "新名称"
        with pytest.raises(HTTPException) as exc:
            endpoint(watchlist_id=2, payload=payload, user={"id": "u1"})
        assert exc.value.status_code == 404
    finally:
        engine.dispose()


def test_watchlist_delete_removes_only_owned_list_and_members(monkeypatch):
    engine, factory = _store(monkeypatch)
    try:
        endpoint = _list_endpoint("/api/v1/watchlists/{watchlist_id}", "DELETE")
        result = endpoint(watchlist_id=1, user={"id": "u1"})
        assert result["status"] == "deleted"
        session = factory()
        owned = session.execute(text(
            "SELECT id FROM user_watchlists WHERE id=1"
        )).scalar_one_or_none()
        other = session.execute(text(
            "SELECT id FROM user_watchlists WHERE id=2"
        )).scalar_one_or_none()
        members = session.execute(text(
            "SELECT stock_code FROM user_watchlist_stocks WHERE watchlist_id=1"
        )).scalars().all()
        session.close()
        assert owned is None
        assert other == 2
        assert members == []
        with pytest.raises(HTTPException) as exc:
            endpoint(watchlist_id=2, user={"id": "u1"})
        assert exc.value.status_code == 404
    finally:
        engine.dispose()
