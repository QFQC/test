"""Owner-scoped research notes with traceable source references."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime
import unicodedata
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive


class EvidenceReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=160)
    url: str = Field(min_length=8, max_length=2048)
    source: str = Field(default="", max_length=80)
    observed_at: str | None = Field(default=None, max_length=40)

    @field_validator("label")
    @classmethod
    def normalize_label(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("证据标签不能为空")
        if any(unicodedata.category(char) == "Cc" for char in normalized):
            raise ValueError("证据标签不能包含控制字符")
        return normalized

    @field_validator("source")
    @classmethod
    def normalize_source(cls, value: str) -> str:
        normalized = value.strip()
        if any(unicodedata.category(char) == "Cc" for char in normalized):
            raise ValueError("证据来源不能包含控制字符")
        return normalized

    @field_validator("observed_at")
    @classmethod
    def validate_observed_at(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if any(unicodedata.category(char) == "Cc" for char in normalized):
            raise ValueError("证据观察时间不能包含控制字符")
        try:
            if len(normalized) == 10:
                date.fromisoformat(normalized)
            else:
                candidate = normalized[:-1] + "+00:00" if normalized.endswith("Z") else normalized
                datetime.fromisoformat(candidate)
        except ValueError as exc:
            raise ValueError("证据观察时间必须是 ISO 8601 日期或日期时间") from exc
        return normalized

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        normalized = value.strip()
        if (
            not normalized
            or any(character.isspace() or ord(character) < 32 for character in normalized)
            or "\\" in normalized
        ):
            raise ValueError("证据链接不能包含空白、控制字符或反斜杠")
        try:
            parsed = urlsplit(normalized)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise ValueError("证据链接主机名或端口无效") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError("证据链接必须是有效的绝对 HTTP/HTTPS URL，且不能包含凭据")
        return normalized


class ResearchNoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=8, max_length=10)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    evidence: list[EvidenceReference] = Field(default_factory=list, max_length=50)


class ResearchNotePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=20000)
    tags: list[str] | None = Field(default=None, max_length=20)
    evidence: list[EvidenceReference] | None = Field(default=None, max_length=50)
    expected_version: int | None = Field(default=None, ge=1)


def _owner(user: dict | None) -> str:
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="研究笔记需要登录账户")
    return str(user["id"])


def _normalize_tags(tags: list[str]) -> list[str]:
    normalized = []
    for tag in tags:
        value = tag.strip()
        if not value or len(value) > 30 or any(
            unicodedata.category(char) == "Cc" for char in value
        ):
            raise HTTPException(
                status_code=422,
                detail="标签不能为空、不能超过 30 个字符且不能包含控制字符",
            )
        if value not in normalized:
            normalized.append(value)
    return normalized


def _decode(row) -> dict:
    result = dict(row)
    for source, target in (("tags_json", "tags"), ("evidence_json", "evidence")):
        raw = result.pop(source)
        result[target] = json.loads(raw) if isinstance(raw, str) else raw
    return result


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research/notes",
        tags=["research-notes"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("")
    def list_notes(code: str | None = None, limit: int = 100,
                   user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        if isinstance(limit, bool) or not 1 <= limit <= 200:
            raise HTTPException(status_code=422, detail="limit 必须在 1 至 200 之间")
        normalized_code = code.strip().lower() if code else None
        if normalized_code and not (
            len(normalized_code) == 8 and normalized_code.startswith(("sh", "sz", "bj"))
            and normalized_code[2:].isdigit()
        ):
            raise HTTPException(status_code=422, detail="股票代码格式无效")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT id,code,strategy_id,title,body,tags_json,evidence_json,created_at,updated_at,lock_version AS version
                FROM stock_research_notes
                WHERE owner_id=:owner AND is_archived=0
                  AND (:code IS NULL OR code=:code)
                ORDER BY updated_at DESC,id DESC LIMIT :limit
            """), {"owner": owner, "code": normalized_code, "limit": limit}).mappings().all()
        return {"items": [_decode(row) for row in rows]}

    @router.post("", status_code=201)
    def create_note(payload: ResearchNoteCreate,
                    user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        code = payload.code.strip().lower()
        if not (len(code) == 8 and code.startswith(("sh", "sz", "bj")) and code[2:].isdigit()):
            raise HTTPException(status_code=422, detail="股票代码格式无效")
        if not payload.title.strip() or not payload.body.strip():
            raise HTTPException(status_code=422, detail="标题和正文不能仅包含空白字符")
        note_id = str(uuid.uuid4())
        now = now_shanghai_naive()
        tags = _normalize_tags(payload.tags)
        evidence = [item.model_dump(mode="json") for item in payload.evidence]
        with SessionLocal() as session:
            if session.execute(text("SELECT id FROM app_users WHERE id=:owner"),
                               {"owner": owner}).scalar_one_or_none() is None:
                raise HTTPException(status_code=401, detail="登录账户不存在或已失效")
            if session.execute(text("SELECT code FROM stocks WHERE code=:code"),
                               {"code": code}).scalar_one_or_none() is None:
                raise HTTPException(status_code=404, detail="股票不在系统股票主数据中")
            session.execute(text("""
                INSERT INTO stock_research_notes
                  (id,owner_id,code,title,body,tags_json,evidence_json,is_archived,created_at,updated_at)
                VALUES (:id,:owner,:code,:title,:body,:tags,:evidence,0,:now,:now)
            """), {
                "id": note_id, "owner": owner, "code": code, "title": payload.title.strip(),
                "body": payload.body, "tags": json.dumps(tags, ensure_ascii=False),
                "evidence": json.dumps(evidence, ensure_ascii=False), "now": now,
            })
            session.commit()
            row = session.execute(text("""
                SELECT id,code,strategy_id,title,body,tags_json,evidence_json,created_at,updated_at,lock_version AS version
                FROM stock_research_notes WHERE id=:id AND owner_id=:owner
            """), {"id": note_id, "owner": owner}).mappings().one()
        return _decode(row)

    @router.get("/{note_id}")
    def get_note(note_id: str, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            row = session.execute(text("""
                SELECT id,code,strategy_id,title,body,tags_json,evidence_json,created_at,updated_at,lock_version AS version
                FROM stock_research_notes
                WHERE id=:id AND owner_id=:owner AND is_archived=0
            """), {"id": note_id, "owner": owner}).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="研究笔记不存在")
        return _decode(row)

    @router.patch("/{note_id}")
    def update_note(note_id: str, payload: ResearchNotePatch,
                    user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        changes = payload.model_dump(exclude_unset=True)
        expected_version = changes.pop("expected_version", None)
        if not changes:
            raise HTTPException(status_code=422, detail="至少提供一个需要修改的字段")
        if expected_version is None:
            raise HTTPException(status_code=422, detail="编辑研究笔记必须提供 expected_version")
        values = {
            "id": note_id, "owner": owner, "now": now_shanghai_naive(),
            "expected_version": expected_version,
        }
        assignments = ["updated_at=:now"]
        if "title" in changes:
            if changes["title"] is None:
                raise HTTPException(status_code=422, detail="标题不能为 null")
            values["title"] = changes["title"].strip()
            if not values["title"]:
                raise HTTPException(status_code=422, detail="标题不能仅包含空白字符")
            assignments.append("title=:title")
        if "body" in changes:
            if changes["body"] is None:
                raise HTTPException(status_code=422, detail="正文不能为 null")
            values["body"] = changes["body"]
            if not values["body"].strip():
                raise HTTPException(status_code=422, detail="正文不能仅包含空白字符")
            assignments.append("body=:body")
        if "tags" in changes:
            if changes["tags"] is None:
                raise HTTPException(status_code=422, detail="标签不能为 null")
            values["tags"] = json.dumps(_normalize_tags(changes["tags"]), ensure_ascii=False)
            assignments.append("tags_json=:tags")
        if "evidence" in changes:
            if changes["evidence"] is None:
                raise HTTPException(status_code=422, detail="证据列表不能为 null")
            values["evidence"] = json.dumps(
                [item.model_dump(mode="json") for item in payload.evidence],
                ensure_ascii=False,
            )
            assignments.append("evidence_json=:evidence")
        with SessionLocal() as session:
            result = session.execute(text(
                "UPDATE stock_research_notes SET " + ",".join(assignments)
                + ",lock_version=lock_version+1"
                + " WHERE id=:id AND owner_id=:owner AND is_archived=0"
                + " AND lock_version=:expected_version"
            ), values)
            session.commit()
            if result.rowcount != 1:
                exists = session.execute(text("""
                    SELECT id FROM stock_research_notes
                    WHERE id=:id AND owner_id=:owner AND is_archived=0
                """), {"id": note_id, "owner": owner}).scalar_one_or_none()
                if exists is not None:
                    raise HTTPException(
                        status_code=409,
                        detail="研究笔记已被其他操作更新，请重新加载最新内容后再编辑",
                    )
                raise HTTPException(status_code=404, detail="研究笔记不存在")
            row = session.execute(text("""
                SELECT id,code,strategy_id,title,body,tags_json,evidence_json,created_at,updated_at,lock_version AS version
                FROM stock_research_notes WHERE id=:id AND owner_id=:owner
            """), {"id": note_id, "owner": owner}).mappings().one()
        return _decode(row)

    @router.delete("/{note_id}")
    def archive_note(note_id: str, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            result = session.execute(text("""
                UPDATE stock_research_notes SET is_archived=1,updated_at=:now
                WHERE id=:id AND owner_id=:owner AND is_archived=0
            """), {"id": note_id, "owner": owner, "now": now_shanghai_naive()})
            session.commit()
        if result.rowcount != 1:
            raise HTTPException(status_code=404, detail="研究笔记不存在")
        return {"id": note_id, "archived": True}

    return router
