"""Account-scoped price threshold alert rules and auditable trigger events.

Evaluation uses only the latest DailyBar with an explicit passed DataQuality
record. The endpoint is intentionally idempotent per rule and trading date;
a scheduler can call the same service without changing alert semantics.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import unicodedata

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive


class PriceRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=10)
    direction: str = Field(pattern="^(above|below)$")
    target_price: Decimal = Field(gt=0, le=Decimal("9999999.9999"))
    source: str = Field(default="baostock", min_length=1, max_length=30)


def _owner(user: dict | None) -> str:
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="价格预警规则需要登录账户")
    return str(user["id"])


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research/alerts/price-rules",
        tags=["price-alert-rules"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("")
    def list_rules(user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT id,code,direction,target_price,source,is_active,
                       created_at,updated_at,last_evaluated_date
                FROM stock_price_alert_rules
                WHERE owner_id=:owner ORDER BY created_at DESC,id
            """), {"owner": owner_id}).mappings().all()
        return {"items": [dict(row) for row in rows]}

    @router.post("", status_code=201)
    def create_rule(payload: PriceRuleCreate, user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        code = payload.code.strip().lower()
        if not (len(code) == 8 and code.startswith(("sh", "sz", "bj")) and code[2:].isascii() and code[2:].isdigit()):
            raise HTTPException(status_code=422, detail="股票代码须使用 sh/sz/bj 前缀")
        if payload.direction not in {"above", "below"}:
            raise HTTPException(status_code=422, detail="direction 只能为 above 或 below")
        source = payload.source.strip()
        if not source:
            raise HTTPException(status_code=422, detail="source 不能为空")
        if any(unicodedata.category(char) == "Cc" for char in source):
            raise HTTPException(status_code=422, detail="source 不能包含控制字符")
        try:
            source.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise HTTPException(status_code=422, detail="source 包含无效 Unicode 字符") from exc
        with SessionLocal() as session:
            lock_suffix = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
            owner_exists = session.execute(
                text("SELECT id FROM app_users WHERE id=:owner" + lock_suffix),
                {"owner": owner_id},
            ).scalar_one_or_none()
            if owner_exists is None:
                raise HTTPException(status_code=401, detail="登录账户不存在或已失效")
            exists = session.execute(
                text("SELECT code FROM stocks WHERE code=:code"), {"code": code}
            ).scalar_one_or_none()
            if exists is None:
                raise HTTPException(status_code=404, detail="股票不在系统股票主数据中")
            active_count = session.execute(text("""
                SELECT COUNT(*) FROM stock_price_alert_rules
                WHERE owner_id=:owner AND is_active=1
            """), {"owner": owner_id}).scalar_one()
            if active_count >= 200:
                raise HTTPException(status_code=409, detail="每个账户最多创建 200 条启用中的价格预警规则")
            result = session.execute(text("""
                INSERT INTO stock_price_alert_rules
                    (owner_id,code,direction,target_price,source,is_active,created_at,updated_at)
                VALUES (:owner,:code,:direction,:price,:source,1,:now,:now)
            """), {
                "owner": owner_id, "code": code, "direction": payload.direction,
                "price": str(payload.target_price), "source": source,
                "now": now_shanghai_naive(),
            })
            session.commit()
            rule_id = result.lastrowid
            row = session.execute(text("""
                SELECT id,code,direction,target_price,source,is_active,created_at,updated_at
                FROM stock_price_alert_rules WHERE id=:id AND owner_id=:owner
            """), {"id": rule_id, "owner": owner_id}).mappings().one()
        return dict(row)

    @router.delete("/{rule_id}")
    def delete_rule(rule_id: int, user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        with SessionLocal() as session:
            result = session.execute(text("""
                UPDATE stock_price_alert_rules SET is_active=0,updated_at=:now WHERE id=:id AND owner_id=:owner
            """), {"id": rule_id, "owner": owner_id, "now": now_shanghai_naive()})
            session.commit()
            if result.rowcount != 1:
                raise HTTPException(status_code=404, detail="预警规则不存在")
        return {"deleted": True, "disabled": True, "rule_id": rule_id}

    @router.post("/evaluate")
    def evaluate_rules(user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        from ashare.data.price_alert_rules_service import evaluate_price_alert_rules
        return evaluate_price_alert_rules(owner_id=owner_id)

    @router.get("/events")
    def list_events(limit: int = 100, user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        if isinstance(limit, bool) or not 1 <= limit <= 500:
            raise HTTPException(status_code=422, detail="limit 必须在 1 至 500 之间")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT e.id,e.rule_id,e.code,e.trade_date,e.observed_price,e.target_price,
                       e.is_read,e.read_at,e.created_at,r.direction
                FROM stock_price_alert_events e
                JOIN stock_price_alert_rules r ON r.id=e.rule_id
                WHERE e.owner_id=:owner
                ORDER BY e.created_at DESC,e.id DESC LIMIT :limit
            """), {"owner": owner_id, "limit": limit}).mappings().all()
            unread_count = session.execute(text("""
                SELECT COUNT(*) FROM stock_price_alert_events
                WHERE owner_id=:owner AND is_read=0
            """), {"owner": owner_id}).scalar_one()
        return {"items": [dict(row) for row in rows], "unread_count": int(unread_count)}

    @router.patch("/events/{event_id}/read")
    def mark_event_read(event_id: int, user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        with SessionLocal() as session:
            updated = session.execute(text("""
                UPDATE stock_price_alert_events
                SET is_read=1,read_at=COALESCE(read_at,:now)
                WHERE id=:id AND owner_id=:owner
            """), {"id": event_id, "owner": owner_id, "now": now_shanghai_naive()})
            if updated.rowcount == 0:
                # MySQL may report zero for an already-read row when no values
                # changed. Distinguish that idempotent case from a missing or
                # foreign-owned event without trusting a prior read.
                exists = session.execute(text("""
                    SELECT id FROM stock_price_alert_events
                    WHERE id=:id AND owner_id=:owner
                """), {"id": event_id, "owner": owner_id}).scalar_one_or_none()
                if exists is None:
                    raise HTTPException(status_code=404, detail="预警记录不存在")
            session.commit()
        return {"event_id": event_id, "is_read": True}

    @router.post("/events/read-all")
    def mark_all_events_read(user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        with SessionLocal() as session:
            result = session.execute(text("""
                UPDATE stock_price_alert_events
                SET is_read=1,read_at=COALESCE(read_at,:now)
                WHERE owner_id=:owner AND is_read=0
            """), {"owner": owner_id, "now": now_shanghai_naive()})
            session.commit()
        return {"updated": int(result.rowcount or 0), "is_read": True}

    @router.get("/deliveries")
    def list_deliveries(limit: int = 100, user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        if isinstance(limit, bool) or not 1 <= limit <= 500:
            raise HTTPException(status_code=422, detail="limit 必须在 1 至 500 之间")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT d.id,d.event_id,d.channel,d.status,d.attempt_count,
                       d.delivered_at,d.last_error_code,d.created_at,d.updated_at,
                       e.code,e.trade_date,e.observed_price,e.target_price
                FROM stock_price_alert_deliveries d
                JOIN stock_price_alert_events e ON e.id=d.event_id AND e.owner_id=d.owner_id
                WHERE d.owner_id=:owner
                ORDER BY d.created_at DESC,d.id DESC LIMIT :limit
            """), {"owner": owner_id, "limit": limit}).mappings().all()
        return {"items": [dict(row) for row in rows]}

    return router
