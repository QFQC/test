"""Owner-scoped, versioned workspace layout persistence for V1.3.0."""
from __future__ import annotations
import json
import unicodedata
import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from ashare.database import SessionLocal, now_shanghai_naive


def _owner(user: dict | None) -> str:
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="工作区布局需要登录账户")
    return str(user["id"])


_BIDI_CONTROLS = {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}


def _has_unsafe_text_control(value: str) -> bool:
    return any(
        unicodedata.category(char) == "Cc" or unicodedata.bidirectional(char) in _BIDI_CONTROLS
        for char in value
    )


def _validate_layout(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("布局必须是 JSON 对象")
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("布局必须是有限且可序列化的 JSON") from exc
    try:
        encoded_size = len(encoded.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("布局包含无效 Unicode 字符") from exc
    if encoded_size > 32768:
        raise ValueError("布局内容不能超过 32 KiB")
    def inspect_node(node, depth=0):
        if depth > 8:
            raise ValueError("布局嵌套深度不能超过 8 层")
        if isinstance(node, dict):
            if len(node) > 100:
                raise ValueError("单个布局对象最多包含 100 个字段")
            for key, child in node.items():
                if (not isinstance(key, str) or key in {"__proto__", "prototype", "constructor"}
                        or _has_unsafe_text_control(key)):
                    raise ValueError("布局字段名无效")
                inspect_node(child, depth + 1)
        elif isinstance(node, list):
            if len(node) > 200:
                raise ValueError("布局数组最多包含 200 项")
            for child in node:
                inspect_node(child, depth + 1)
        elif isinstance(node, str):
            if _has_unsafe_text_control(node):
                raise ValueError("布局文本不能包含控制字符")
        elif node is not None and not isinstance(node, (int, float, bool)):
            raise ValueError("布局包含不支持的数据类型")
    inspect_node(value)
    return value


class WorkspacePreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    theme: str = Field(default="dark", pattern="^(dark|light|system)$")
    number_decimals: int = Field(default=3, ge=0, le=6)
    color_scheme: str = Field(default="red-up", pattern="^(red-up|green-up)$")
    default_market: str = Field(default="sh", pattern="^(sh|sz|bj)$")
    chart_period: str = Field(default="daily", pattern="^(daily|weekly|monthly)$")
    chart_adjust: str = Field(default="qfq", pattern="^(qfq|hfq|none)$")


class WorkspaceLayoutCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    layout: dict
    make_default: bool = False
    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("布局名称不能为空")
        if value == "__system_preferences__":
            raise ValueError("该名称为系统保留名称")
        if _has_unsafe_text_control(value):
            raise ValueError("布局名称不能包含控制字符")
        return value
    @field_validator("layout")
    @classmethod
    def validate_layout(cls, value: dict) -> dict:
        return _validate_layout(value)


class WorkspaceLayoutUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=80)
    layout: dict | None = None
    expected_version: int = Field(ge=1)
    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("布局名称不能为 null")
        value = value.strip()
        if not value:
            raise ValueError("布局名称不能为空")
        if value == "__system_preferences__":
            raise ValueError("该名称为系统保留名称")
        if any(unicodedata.category(char) == "Cc" for char in value):
            raise ValueError("布局名称不能包含控制字符")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("布局名称包含无效 Unicode 字符") from exc
        return value
    @field_validator("layout")
    @classmethod
    def validate_layout(cls, value: dict | None) -> dict | None:
        if value is None:
            raise ValueError("布局内容不能为 null")
        return _validate_layout(value)


def _decode(row) -> dict:
    result = dict(row)
    raw = result.pop("layout_json")
    try:
        if not isinstance(raw, str):
            raise ValueError("stored layout must be JSON text")
        if len(raw.encode("utf-8")) > 32768:
            raise ValueError("stored layout exceeds size limit")

        def reject_duplicate_keys(pairs):
            parsed = {}
            for key, value in pairs:
                if key in parsed:
                    raise ValueError("duplicate JSON key")
                parsed[key] = value
            return parsed

        def reject_nonfinite_constant(value):
            raise ValueError("non-standard JSON numeric constant")

        decoded = json.loads(
            raw,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_nonfinite_constant,
        )
        result["layout"] = _validate_layout(decoded)
    except (UnicodeEncodeError, ValueError, TypeError, RecursionError) as exc:
        raise HTTPException(status_code=500, detail="已保存的工作区布局数据无效") from exc
    result["is_default"] = bool(result["is_default"])
    return result


def _lock_owner(session, owner: str) -> None:
    suffix = " FOR UPDATE" if session.bind.dialect.name == "mysql" else ""
    exists = session.execute(text("SELECT id FROM app_users WHERE id=:owner" + suffix),
                             {"owner": owner}).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=401, detail="登录账户不存在或已失效")


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(prefix="/api/v1/workspace/layouts", tags=["workspace-layouts"],
                       dependencies=[Depends(user_dependency)])

    @router.get("")
    def list_layouts(user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT id,name,layout_json,is_default,version,created_at,updated_at
                FROM stock_workspace_layouts WHERE owner_id=:owner AND name<>'__system_preferences__'
                ORDER BY is_default DESC,updated_at DESC,id
            """), {"owner": owner}).mappings().all()
        return {"items": [_decode(row) for row in rows]}

    @router.post("", status_code=201)
    def create_layout(payload: WorkspaceLayoutCreate, user: dict | None = Depends(user_dependency)):
        owner, layout_id, now = _owner(user), str(uuid.uuid4()), now_shanghai_naive()
        with SessionLocal() as session:
            _lock_owner(session, owner)
            if payload.make_default:
                session.execute(text(
                    "UPDATE stock_workspace_layouts SET is_default=0 WHERE owner_id=:owner"
                ), {"owner": owner})
            try:
                session.execute(text("""
                    INSERT INTO stock_workspace_layouts
                      (id,owner_id,name,layout_json,is_default,version,created_at,updated_at)
                    VALUES (:id,:owner,:name,:layout,:is_default,1,:now,:now)
                """), {"id": layout_id, "owner": owner, "name": payload.name,
                       "layout": json.dumps(payload.layout, ensure_ascii=False, allow_nan=False),
                       "is_default": int(payload.make_default), "now": now})
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise HTTPException(status_code=409, detail="同名工作区布局已存在") from exc
            row = session.execute(text("""
                SELECT id,name,layout_json,is_default,version,created_at,updated_at
                FROM stock_workspace_layouts WHERE id=:id AND owner_id=:owner
            """), {"id": layout_id, "owner": owner}).mappings().one()
        return _decode(row)

    @router.get("/preferences")
    def get_preferences(user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            row = session.execute(text("""
                SELECT layout_json FROM stock_workspace_layouts
                WHERE owner_id=:owner AND name='__system_preferences__'
            """), {"owner": owner}).mappings().one_or_none()
        if row is None:
            return WorkspacePreferences().model_dump()
        raw = row["layout_json"]
        decoded = json.loads(raw) if isinstance(raw, str) else raw
        decoded = _validate_layout(decoded)
        try:
            return WorkspacePreferences.model_validate(decoded).model_dump()
        except Exception as exc:
            raise HTTPException(status_code=500, detail="已保存的个人偏好无效") from exc

    @router.put("/preferences")
    def save_preferences(payload: WorkspacePreferences,
                         user: dict | None = Depends(user_dependency)):
        owner, now = _owner(user), now_shanghai_naive()
        encoded = json.dumps(payload.model_dump(), ensure_ascii=False, allow_nan=False)
        with SessionLocal() as session:
            _lock_owner(session, owner)
            row = session.execute(text("""
                SELECT id FROM stock_workspace_layouts
                WHERE owner_id=:owner AND name='__system_preferences__'
            """), {"owner": owner}).scalar_one_or_none()
            if row is None:
                session.execute(text("""
                    INSERT INTO stock_workspace_layouts
                      (id,owner_id,name,layout_json,is_default,version,created_at,updated_at)
                    VALUES (:id,:owner,'__system_preferences__',:layout,0,1,:now,:now)
                """), {"id": str(uuid.uuid4()), "owner": owner, "layout": encoded, "now": now})
            else:
                session.execute(text("""
                    UPDATE stock_workspace_layouts
                    SET layout_json=:layout,version=version+1,updated_at=:now
                    WHERE id=:id AND owner_id=:owner
                """), {"id": row, "owner": owner, "layout": encoded, "now": now})
            session.commit()
        return payload.model_dump()

    @router.get("/{layout_id}")
    def get_layout(layout_id: str, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            row = session.execute(text("""
                SELECT id,name,layout_json,is_default,version,created_at,updated_at
                FROM stock_workspace_layouts WHERE id=:id AND owner_id=:owner
            """), {"id": layout_id, "owner": owner}).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="工作区布局不存在")
        return _decode(row)

    @router.put("/{layout_id}")
    def update_layout(layout_id: str, payload: WorkspaceLayoutUpdate,
                      user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        changes = payload.model_dump(exclude={"expected_version"}, exclude_unset=True)
        if not changes:
            raise HTTPException(status_code=422, detail="至少提供布局名称或布局内容")
        assignments, values = ["version=version+1", "updated_at=:now"], {
            "id": layout_id, "owner": owner, "version": payload.expected_version,
            "now": now_shanghai_naive()}
        if "name" in changes:
            assignments.append("name=:name")
            values["name"] = changes["name"]
        if "layout" in changes:
            assignments.append("layout_json=:layout")
            values["layout"] = json.dumps(changes["layout"], ensure_ascii=False, allow_nan=False)
        with SessionLocal() as session:
            # Serialize updates with delete/default/reset operations so the
            # post-update read cannot race a concurrent owner-scoped delete.
            _lock_owner(session, owner)
            try:
                result = session.execute(text(
                    "UPDATE stock_workspace_layouts SET " + ",".join(assignments)
                    + " WHERE id=:id AND owner_id=:owner AND version=:version"
                ), values)
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise HTTPException(status_code=409, detail="同名工作区布局已存在") from exc
            if result.rowcount != 1:
                exists = session.execute(text(
                    "SELECT version FROM stock_workspace_layouts WHERE id=:id AND owner_id=:owner"
                ), {"id": layout_id, "owner": owner}).scalar_one_or_none()
                if exists is None:
                    raise HTTPException(status_code=404, detail="工作区布局不存在")
                raise HTTPException(status_code=409, detail="工作区布局版本已变化，请先重新加载")
            row = session.execute(text("""
                SELECT id,name,layout_json,is_default,version,created_at,updated_at
                FROM stock_workspace_layouts WHERE id=:id AND owner_id=:owner
            """), {"id": layout_id, "owner": owner}).mappings().one()
        return _decode(row)

    @router.post("/{layout_id}/default")
    def set_default(layout_id: str, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            _lock_owner(session, owner)
            exists = session.execute(text(
                "SELECT id FROM stock_workspace_layouts WHERE id=:id AND owner_id=:owner"
            ), {"id": layout_id, "owner": owner}).scalar_one_or_none()
            if exists is None:
                raise HTTPException(status_code=404, detail="工作区布局不存在")
            now = now_shanghai_naive()
            # Default-state changes are versioned too, so clients holding an
            # older layout snapshot can detect that the persisted layout state
            # changed. Avoid incrementing versions on an idempotent repeat.
            session.execute(text("""
                UPDATE stock_workspace_layouts
                SET is_default=0,version=version+1,updated_at=:now
                WHERE owner_id=:owner AND id<>:id AND is_default=1
            """), {"owner": owner, "id": layout_id, "now": now})
            session.execute(text("""
                UPDATE stock_workspace_layouts
                SET is_default=1,version=version+1,updated_at=:now
                WHERE id=:id AND owner_id=:owner AND is_default=0
            """), {"id": layout_id, "owner": owner, "now": now})
            session.commit()
            row = session.execute(text("""
                SELECT id,name,layout_json,is_default,version,created_at,updated_at
                FROM stock_workspace_layouts WHERE id=:id AND owner_id=:owner
            """), {"id": layout_id, "owner": owner}).mappings().one()
        return _decode(row)

    @router.delete("/{layout_id}")
    def delete_layout(layout_id: str, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            # Serialize deletion with create/default/reset operations for this owner.
            # Otherwise a concurrent set_default can pass its existence check,
            # lose the row to DELETE, and fail its final SELECT after commit.
            _lock_owner(session, owner)
            result = session.execute(text(
                "DELETE FROM stock_workspace_layouts WHERE id=:id AND owner_id=:owner"
            ), {"id": layout_id, "owner": owner})
            session.commit()
        if result.rowcount != 1:
            raise HTTPException(status_code=404, detail="工作区布局不存在")
        return {"deleted": True, "id": layout_id}

    @router.post("/reset")
    def reset_workspace(user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            _lock_owner(session, owner)
            session.execute(text("""
                UPDATE stock_workspace_layouts
                SET is_default=0,version=version+1,updated_at=:now
                WHERE owner_id=:owner AND is_default=1
            """), {"owner": owner, "now": now_shanghai_naive()})
            session.commit()
        return {"reset": True, "default_layout": {}}
    return router
