"""Account-scoped price threshold alert rules and auditable trigger events.

Evaluation uses only the latest DailyBar with an explicit passed DataQuality
record. The endpoint is intentionally idempotent per rule and trading date;
a scheduler can call the same service without changing alert semantics.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive


class PriceRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=10)
    direction: str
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
        if not (len(code) == 8 and code.startswith(("sh", "sz", "bj")) and code[2:].isdigit()):
            raise HTTPException(status_code=422, detail="股票代码须使用 sh/sz/bj 前缀")
        if payload.direction not in {"above", "below"}:
            raise HTTPException(status_code=422, detail="direction 只能为 above 或 below")
        source = payload.source.strip()
        if not source:
            raise HTTPException(status_code=422, detail="source 不能为空")
        with SessionLocal() as session:
            exists = session.execute(
                text("SELECT code FROM stocks WHERE code=:code"), {"code": code}
            ).scalar_one_or_none()
            if exists is None:
                raise HTTPException(status_code=404, detail="股票不在系统股票主数据中")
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
        now = now_shanghai_naive()
        with SessionLocal() as session:
            rules = session.execute(text("""
                SELECT id,code,direction,target_price,source
                FROM stock_price_alert_rules
                WHERE owner_id=:owner AND is_active=1
                ORDER BY id
            """), {"owner": owner_id}).mappings().all()
            triggered = []
            unavailable = []
            for rule in rules:
                bar = session.execute(text("""
                    SELECT b.trade_date,b.close
                    FROM daily_bars b
                    WHERE b.code=:code AND b.source=:source AND b.adjust_type='none'
                      AND b.trade_date=(SELECT MAX(x.trade_date) FROM daily_bars x
                        WHERE x.code=b.code AND x.source=b.source
                          AND x.adjust_type=b.adjust_type)
                      AND EXISTS (SELECT 1 FROM data_quality q
                        WHERE q.code=b.code AND q.trade_date=b.trade_date
                          AND q.source=b.source AND q.adjust_type=b.adjust_type
                          AND q.quality_status='passed')
                      AND NOT EXISTS (SELECT 1 FROM data_quality q
                        WHERE q.code=b.code AND q.trade_date=b.trade_date
                          AND q.source=b.source AND q.adjust_type=b.adjust_type
                          AND q.quality_status<>'passed')
                    LIMIT 1
                """), {"code": rule["code"], "source": rule["source"]}).mappings().one_or_none()
                if bar is None:
                    unavailable.append(rule["id"])
                    continue
                close = Decimal(str(bar["close"]))
                target = Decimal(str(rule["target_price"]))
                hit = close >= target if rule["direction"] == "above" else close <= target
                session.execute(text("""
                    UPDATE stock_price_alert_rules
                    SET last_evaluated_date=:trade_date,updated_at=:now
                    WHERE id=:id AND owner_id=:owner
                """), {"trade_date": bar["trade_date"], "now": now,
                       "id": rule["id"], "owner": owner_id})
                if not hit:
                    continue
                result = session.execute(text("""
                    INSERT IGNORE INTO stock_price_alert_events
                        (rule_id,owner_id,code,trade_date,observed_price,target_price,created_at)
                    VALUES (:rule,:owner,:code,:trade_date,:observed,:target,:now)
                """), {"rule": rule["id"], "owner": owner_id, "code": rule["code"],
                       "trade_date": bar["trade_date"], "observed": str(close),
                       "target": str(target), "now": now})
                if result.rowcount == 1:
                    triggered.append({"rule_id": rule["id"], "code": rule["code"],
                                      "trade_date": bar["trade_date"].isoformat(),
                                      "observed_price": str(close), "target_price": str(target),
                                      "direction": rule["direction"]})
            session.commit()
        return {"triggered": triggered, "unavailable_rule_ids": unavailable,
                "evaluated_rules": len(rules), "evaluated_at": now.isoformat()}

    @router.get("/events")
    def list_events(limit: int = 100, user: dict | None = Depends(user_dependency)):
        owner_id = _owner(user)
        if isinstance(limit, bool) or not 1 <= limit <= 500:
            raise HTTPException(status_code=422, detail="limit 必须在 1 至 500 之间")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT e.id,e.rule_id,e.code,e.trade_date,e.observed_price,e.target_price,
                       e.created_at,r.direction
                FROM stock_price_alert_events e
                JOIN stock_price_alert_rules r ON r.id=e.rule_id
                WHERE e.owner_id=:owner
                ORDER BY e.created_at DESC,e.id DESC LIMIT :limit
            """), {"owner": owner_id, "limit": limit}).mappings().all()
        return {"items": [dict(row) for row in rows]}

    return router
