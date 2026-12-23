"""Owner-scoped strategy editor and immutable version history API."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ashare.strategies.strategy_version_service import (
    StrategyVersionError, archive_strategy, copy_strategy, create_strategy,
    create_version, get_version, list_templates, list_user_strategies,
    list_versions, rename_strategy,
)


class StrategyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    strategy_key: str = Field(min_length=1, max_length=80)
    params: dict = Field(default_factory=dict)
    change_note: str = Field(default="初始版本", max_length=500)


class StrategyVersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    params: dict
    change_note: str = Field(min_length=1, max_length=500)


class StrategyRename(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)


class StrategyCopy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    version_number: int | None = Field(default=None, ge=1)


def _owner(user):
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="策略管理需要登录账户")
    return str(user["id"])


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except StrategyVersionError as exc:
        message = str(exc)
        status = 404 if "不存在" in message else 409 if "已存在" in message or "归档" in message else 422
        raise HTTPException(status_code=status, detail=message) from exc


def build_router(user_dependency):
    router = APIRouter(prefix="/api/v1/strategies", tags=["strategies"],
                       dependencies=[Depends(user_dependency)])

    @router.get("/templates")
    def templates(user=Depends(user_dependency)):
        _owner(user)
        return {"items": list_templates()}

    @router.get("/mine")
    def strategies(include_archived: bool = False, user=Depends(user_dependency)):
        owner = _owner(user)
        items = list_user_strategies(owner)
        if not include_archived:
            items = [item for item in items if not item["is_archived"]]
        return {"items": items}

    @router.post("", status_code=201)
    def create(payload: StrategyCreate, user=Depends(user_dependency)):
        return _call(create_strategy, _owner(user), name=payload.name,
                     strategy_key=payload.strategy_key, params=payload.params,
                     change_note=payload.change_note)

    @router.get("/{strategy_id}/versions")
    def versions(strategy_id: str, user=Depends(user_dependency)):
        return {"items": _call(list_versions, _owner(user), strategy_id)}

    @router.get("/{strategy_id}/versions/{version_number}")
    def version(strategy_id: str, version_number: int, user=Depends(user_dependency)):
        return _call(get_version, _owner(user), strategy_id, version_number)

    @router.post("/{strategy_id}/versions", status_code=201)
    def save_version(strategy_id: str, payload: StrategyVersionCreate, user=Depends(user_dependency)):
        return _call(create_version, _owner(user), strategy_id,
                     params=payload.params, change_note=payload.change_note)

    @router.post("/{strategy_id}/copy", status_code=201)
    def copy(strategy_id: str, payload: StrategyCopy, user=Depends(user_dependency)):
        return _call(copy_strategy, _owner(user), strategy_id, name=payload.name,
                     version_number=payload.version_number)

    @router.patch("/{strategy_id}")
    def rename(strategy_id: str, payload: StrategyRename, user=Depends(user_dependency)):
        return _call(rename_strategy, _owner(user), strategy_id, payload.name)

    @router.delete("/{strategy_id}")
    def archive(strategy_id: str, user=Depends(user_dependency)):
        return _call(archive_strategy, _owner(user), strategy_id)

    return router
