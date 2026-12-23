from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ashare.data import stock_research_notes_api as notes_api


@pytest.fixture
def notes_store(monkeypatch):
    engine = create_engine("sqlite://")
    factory = sessionmaker(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE app_users (id VARCHAR(64) PRIMARY KEY)"))
        connection.execute(text("CREATE TABLE stocks (code VARCHAR(10) PRIMARY KEY)"))
        connection.execute(text("""
            CREATE TABLE stock_research_notes (
                id CHAR(36) PRIMARY KEY, owner_id VARCHAR(64) NOT NULL,
                code VARCHAR(10) NOT NULL, strategy_id CHAR(36) NULL, title VARCHAR(200) NOT NULL,
                body TEXT NOT NULL, tags_json TEXT NOT NULL,
                evidence_json TEXT NOT NULL, is_archived INTEGER NOT NULL,
                lock_version INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
            )
        """))
        connection.execute(text("INSERT INTO app_users(id) VALUES ('owner-a'),('owner-b')"))
        connection.execute(text("INSERT INTO stocks(code) VALUES ('sh600000')"))
    monkeypatch.setattr(notes_api, "SessionLocal", factory)
    monkeypatch.setattr(notes_api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 10, 0, 0))
    yield engine
    engine.dispose()


def _endpoints():
    router = notes_api.build_router(lambda: {"id": "owner-a", "role": "user"})
    return {(route.path, method): route.endpoint
            for route in router.routes for method in (route.methods or set())}


def test_research_notes_are_owner_scoped_and_archiveable(notes_store):
    from ashare.data.stock_research_notes_api import ResearchNoteCreate, ResearchNotePatch

    endpoints = _endpoints()
    create = endpoints[("/api/v1/research/notes", "POST")]
    created = create(
        ResearchNoteCreate(
            code="sh600000",
            title="银行股跟踪",
            body="记录真实公告和财务证据。",
            tags=["银行", "长期"],
            evidence=[{"label": "公告来源", "url": "https://example.com/notice", "source": "exchange"}],
        ),
        user={"id": "owner-a", "role": "user"},
    )
    assert created["code"] == "sh600000"
    assert created["tags"] == ["银行", "长期"]
    assert created["evidence"][0]["source"] == "exchange"

    list_notes = endpoints[("/api/v1/research/notes", "GET")]
    assert len(list_notes(code="sh600000", limit=50, user={"id": "owner-a"} )["items"]) == 1
    assert list_notes(code="sh600000", limit=50, user={"id": "owner-b"})["items"] == []

    get_note = endpoints[("/api/v1/research/notes/{note_id}", "GET")]
    with pytest.raises(HTTPException) as missing:
        get_note(created["id"], user={"id": "owner-b"})
    assert missing.value.status_code == 404

    update = endpoints[("/api/v1/research/notes/{note_id}", "PATCH")]
    changed = update(
        created["id"],
        ResearchNotePatch(title="银行股跟踪（更新）", tags=["银行", "估值"], expected_version=created["version"]),
        user={"id": "owner-a"},
    )
    assert changed["title"] == "银行股跟踪（更新）"
    assert changed["tags"] == ["银行", "估值"]

    archive = endpoints[("/api/v1/research/notes/{note_id}", "DELETE")]
    assert archive(created["id"], user={"id": "owner-a"})["archived"] is True
    assert list_notes(code="sh600000", limit=50, user={"id": "owner-a"})["items"] == []


def test_research_note_rejects_non_http_evidence_urls():
    from pydantic import ValidationError
    from ashare.data.stock_research_notes_api import EvidenceReference

    with pytest.raises(ValidationError):
        EvidenceReference(label="unsafe", url="javascript:alert(1)")


def test_research_note_requires_existing_stock_and_valid_code(notes_store):
    from pydantic import ValidationError
    from ashare.data.stock_research_notes_api import ResearchNoteCreate

    create = _endpoints()[("/api/v1/research/notes", "POST")]
    with pytest.raises(HTTPException) as missing:
        create(
            ResearchNoteCreate(code="sz000002", title="missing", body="No source data."),
            user={"id": "owner-a"},
        )
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as invalid:
        create(
            ResearchNoteCreate(code="not-a-code", title="invalid", body="Invalid code."),
            user={"id": "owner-a"},
        )
    assert invalid.value.status_code == 422
