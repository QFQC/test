"""Owner-scoped configurable alert rules, event history and delivery preferences."""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive

RULE_TYPES = {"price", "indicator", "volume_price", "financial", "announcement", "corporate_action", "model_signal"}
NUMERIC_OPERATORS = {"gte", "lte"}
FINANCIAL_FIELDS = {
    "roe", "debt_to_assets", "revenue_growth", "profit_growth", "gross_margin",
    "current_ratio", "quick_ratio", "operating_cashflow_to_revenue", "eps", "bps",
}
CORPORATE_EVENT_TYPES = {
    "dividend", "bonus_issue", "rights_issue", "split", "consolidation",
    "suspension", "resumption", "delisting",
}


def _owner(user: dict | None) -> str:
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="智能预警需要登录账户")
    return str(user["id"])


def _code(value: str) -> str:
    normalized = value.strip().lower()
    if not re.fullmatch(r"(sh|sz|bj)[0-9]{6}", normalized):
        raise ValueError("股票代码须使用 sh/sz/bj 前缀和 6 位数字")
    return normalized


def _condition(rule_type: str, value: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("condition 必须是 JSON 对象")
    if rule_type in {"price", "indicator", "volume_price", "financial"}:
        expected = ({"operator", "value"} if rule_type == "price" else
                    {"indicator", "operator", "value"} if rule_type == "indicator" else
                    {"metric", "operator", "value"} if rule_type == "volume_price" else
                    {"field", "operator", "value"})
        if set(value) != expected:
            raise ValueError("数值规则 condition 字段不完整或包含未知字段")
        if value["operator"] not in NUMERIC_OPERATORS:
            raise ValueError("operator 仅支持 gte/lte")
        threshold = Decimal(str(value["value"]))
        if not threshold.is_finite() or abs(threshold) > Decimal("1000000000000"):
            raise ValueError("value 必须是有限且在允许范围内的数值")
        if rule_type == "price" and threshold <= 0:
            raise ValueError("价格阈值必须大于 0")
        if rule_type == "indicator" and value["indicator"] not in {"ma5", "ma10", "ma20", "rsi14", "macd"}:
            raise ValueError("不支持的技术指标")
        if rule_type == "volume_price" and value["metric"] not in {"volume_ratio_20", "price_change_pct"}:
            raise ValueError("不支持的量价指标")
        if rule_type == "financial" and value["field"] not in FINANCIAL_FIELDS:
            raise ValueError("不支持的财务字段")
        return {**value, "value": str(threshold)}
    if rule_type in {"announcement", "corporate_action"}:
        if set(value) != {"event_type"}:
            raise ValueError("事件规则 condition 仅允许 event_type")
        allowed = CORPORATE_EVENT_TYPES | {"announcement", "regulatory", "risk_notice", "other"}
        if value["event_type"] not in allowed:
            raise ValueError("不支持的公告/公司行为类型")
        if rule_type == "corporate_action" and value["event_type"] not in CORPORATE_EVENT_TYPES:
            raise ValueError("公司行为规则必须选择公司行为事件类型")
        return {"event_type": value["event_type"]}
    if rule_type == "model_signal":
        if set(value) != {"signal_type"} or value["signal_type"] not in {
            "prediction_up", "prediction_down", "confidence_gte", "confidence_lte"
        }:
            raise ValueError("模型信号规则须提供受支持的 signal_type")
        return dict(value)
    raise ValueError("不支持的预警规则类型")


class AlertRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=8, max_length=8)
    rule_type: str
    condition: dict[str, Any]
    source: str = Field(default="baostock", min_length=1, max_length=50)
    valid_from: date | None = None
    valid_until: date | None = None
    frequency: Literal["daily", "once"] = "daily"

    @field_validator("code")
    @classmethod
    def validate_code(cls, value: str) -> str:
        return _code(value)

    @field_validator("rule_type")
    @classmethod
    def validate_type(cls, value: str) -> str:
        if value not in RULE_TYPES:
            raise ValueError("不支持的预警规则类型")
        return value

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        result = value.strip()
        if not result or any(unicodedata.category(ch) == "Cc" for ch in result):
            raise ValueError("source 不能为空或包含控制字符")
        return result

    def normalized_condition(self):
        return _condition(self.rule_type, self.condition)


class AlertRulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    condition: dict[str, Any] | None = None
    is_active: bool | None = None
    valid_from: date | None = None
    valid_until: date | None = None
    frequency: Literal["daily", "once"] | None = None


class AlertPreferenceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    in_app_enabled: bool
    email_enabled: bool = False
    sms_enabled: bool = False
    push_enabled: bool = False


def _decode_json(value):
    if value is None:
        return None
    return json.loads(value) if isinstance(value, str) else value


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research/alerts",
        tags=["smart-alerts"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("/rules")
    def list_rules(user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT id,code,rule_type,condition_json,source,is_active,rule_version,
                       valid_from,valid_until,frequency,last_evaluated_date,created_at,updated_at
                FROM stock_price_alert_rules WHERE owner_id=:owner
                ORDER BY created_at DESC,id DESC
            """), {"owner": owner}).mappings().all()
        items = []
        for row in rows:
            item = dict(row)
            item["condition"] = _decode_json(item.pop("condition_json"))
            items.append(item)
        return {"items": items, "supported_rule_types": sorted(RULE_TYPES)}

    @router.post("/rules", status_code=201)
    def create_rule(payload: AlertRuleCreate, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        condition = payload.normalized_condition()
        now = now_shanghai_naive()
        if payload.valid_from and payload.valid_until and payload.valid_from > payload.valid_until:
            raise HTTPException(status_code=422, detail="valid_from 不能晚于 valid_until")
        if payload.valid_until and payload.valid_until < now.date():
            raise HTTPException(status_code=422, detail="valid_until 不能早于当前日期")
        direction = condition.get("operator", "gte")
        target = condition.get("value")
        with SessionLocal() as session:
            lock = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
            if session.execute(text("SELECT id FROM app_users WHERE id=:owner" + lock),
                               {"owner": owner}).scalar_one_or_none() is None:
                raise HTTPException(status_code=401, detail="登录账户不存在或已失效")
            if session.execute(text("SELECT code FROM stocks WHERE code=:code"),
                               {"code": payload.code}).scalar_one_or_none() is None:
                raise HTTPException(status_code=404, detail="股票不在系统股票主数据中")
            active = session.execute(text("""
                SELECT COUNT(*) FROM stock_price_alert_rules
                WHERE owner_id=:owner AND is_active=1
            """), {"owner": owner}).scalar_one()
            if int(active) >= 200:
                raise HTTPException(status_code=409, detail="每个账户最多创建 200 条启用中的预警规则")
            result = session.execute(text("""
                INSERT INTO stock_price_alert_rules
                  (owner_id,code,direction,target_price,source,is_active,rule_type,condition_json,
                   rule_version,valid_from,valid_until,frequency,created_at,updated_at)
                VALUES (:owner,:code,:direction,:target,:source,1,:type,:condition,1,
                        :valid_from,:valid_until,:frequency,:now,:now)
            """), {
                "owner": owner, "code": payload.code,
                "direction": "above" if direction == "gte" else "below",
                "target": target, "source": payload.source,
                "type": payload.rule_type,
                "condition": json.dumps(condition, ensure_ascii=False, sort_keys=True),
                "valid_from": payload.valid_from, "valid_until": payload.valid_until,
                "frequency": payload.frequency, "now": now,
            })
            session.commit()
            rule_id = result.lastrowid
            row = session.execute(text("""
                SELECT id,code,rule_type,condition_json,source,is_active,rule_version,
                       valid_from,valid_until,frequency,created_at,updated_at
                FROM stock_price_alert_rules WHERE id=:id AND owner_id=:owner
            """), {"id": rule_id, "owner": owner}).mappings().one()
        item = dict(row)
        item["condition"] = _decode_json(item.pop("condition_json"))
        return item

    @router.patch("/rules/{rule_id}")
    def update_rule(rule_id: int, payload: AlertRulePatch, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        changes = payload.model_dump(exclude_unset=True)
        if not changes:
            raise HTTPException(status_code=422, detail="至少提供一个修改字段")
        now = now_shanghai_naive()
        with SessionLocal() as session:
            lock = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
            row = session.execute(text("""
                SELECT id,rule_type,condition_json,valid_from,valid_until,is_active
                FROM stock_price_alert_rules WHERE id=:id AND owner_id=:owner
            """ + lock), {"id": rule_id, "owner": owner}).mappings().one_or_none()
            if row is None:
                raise HTTPException(status_code=404, detail="预警规则不存在")
            assignments = ["updated_at=:now", "rule_version=rule_version+1"]
            values: dict[str, Any] = {"id": rule_id, "owner": owner, "now": now}
            if "condition" in changes:
                if changes["condition"] is None:
                    raise HTTPException(status_code=422, detail="condition 不能为 null")
                normalized = _condition(row["rule_type"], changes["condition"])
                values["condition"] = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
                assignments.append("condition_json=:condition")
                if "operator" in normalized:
                    values["direction"] = "above" if normalized["operator"] == "gte" else "below"
                    values["target"] = normalized["value"]
                    assignments.extend(["direction=:direction", "target_price=:target"])
            for field in ("valid_from", "valid_until", "is_active", "frequency"):
                if field in changes:
                    if field in {"is_active", "frequency"} and changes[field] is None:
                        raise HTTPException(status_code=422, detail=f"{field} 不能为 null")
                    values[field] = changes[field]
                    assignments.append(f"{field}=:{field}")
            valid_from = changes.get("valid_from", row["valid_from"])
            valid_until = changes.get("valid_until", row["valid_until"])
            if valid_from and valid_until and valid_from > valid_until:
                raise HTTPException(status_code=422, detail="valid_from 不能晚于 valid_until")
            if changes.get("is_active") is True and not bool(row["is_active"]):
                lock = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
                session.execute(text("SELECT id FROM app_users WHERE id=:owner" + lock), {"owner": owner}).scalar_one_or_none()
                active = session.execute(text("""
                    SELECT COUNT(*) FROM stock_price_alert_rules
                    WHERE owner_id=:owner AND is_active=1
                """), {"owner": owner}).scalar_one()
                if int(active) >= 200:
                    raise HTTPException(status_code=409, detail="每个账户最多创建 200 条启用中的预警规则")
            session.execute(text("UPDATE stock_price_alert_rules SET " + ",".join(assignments)
                                 + " WHERE id=:id AND owner_id=:owner"), values)
            session.commit()
        return {"rule_id": rule_id, "updated": True, "rule_version_incremented": True}

    @router.post("/rules/{rule_id}/copy", status_code=201)
    def copy_rule(rule_id: int, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        now = now_shanghai_naive()
        with SessionLocal() as session:
            lock = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
            session.execute(text("SELECT id FROM app_users WHERE id=:owner" + lock), {"owner": owner}).scalar_one_or_none()
            row = session.execute(text("""
                SELECT code,direction,target_price,source,rule_type,condition_json,valid_from,valid_until,frequency
                FROM stock_price_alert_rules WHERE id=:id AND owner_id=:owner
            """), {"id": rule_id, "owner": owner}).mappings().one_or_none()
            if row is None:
                raise HTTPException(status_code=404, detail="预警规则不存在")
            active = session.execute(text("""
                SELECT COUNT(*) FROM stock_price_alert_rules WHERE owner_id=:owner AND is_active=1
            """), {"owner": owner}).scalar_one()
            if int(active) >= 200:
                raise HTTPException(status_code=409, detail="每个账户最多创建 200 条启用中的预警规则")
            result = session.execute(text("""
                INSERT INTO stock_price_alert_rules
                  (owner_id,code,direction,target_price,source,is_active,rule_type,condition_json,
                   rule_version,valid_from,valid_until,frequency,created_at,updated_at)
                VALUES (:owner,:code,:direction,:target,:source,1,:type,:condition,1,
                        :valid_from,:valid_until,:frequency,:now,:now)
            """), {
                "owner": owner, "code": row["code"], "direction": row["direction"],
                "target": row["target_price"], "source": row["source"], "type": row["rule_type"],
                "condition": row["condition_json"], "valid_from": row["valid_from"],
                "valid_until": row["valid_until"], "frequency": row["frequency"], "now": now,
            })
            session.commit()
        return {"rule_id": result.lastrowid, "copied_from": rule_id, "is_active": True}


    @router.delete("/rules/{rule_id}")
    def delete_rule(rule_id: int, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        now = now_shanghai_naive()
        with SessionLocal() as session:
            result = session.execute(text("""
                UPDATE stock_price_alert_rules
                SET is_active=0,rule_version=rule_version+1,updated_at=:now
                WHERE id=:id AND owner_id=:owner AND is_active=1
            """), {"id": rule_id, "owner": owner, "now": now})
            if result.rowcount != 1:
                exists = session.execute(text("""
                    SELECT id FROM stock_price_alert_rules WHERE id=:id AND owner_id=:owner
                """), {"id": rule_id, "owner": owner}).scalar_one_or_none()
                if exists is None:
                    raise HTTPException(status_code=404, detail="预警规则不存在")
            session.commit()
        return {"rule_id": rule_id, "deleted": True, "disabled": True,
                "history_preserved": True}

    @router.get("/preferences")
    def get_preferences(user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        with SessionLocal() as session:
            row = session.execute(text("""
                SELECT in_app_enabled,updated_at FROM stock_alert_notification_preferences
                WHERE owner_id=:owner
            """), {"owner": owner}).mappings().one_or_none()
        return {
            "in_app_enabled": bool(row["in_app_enabled"]) if row else True,
            "email_enabled": False, "sms_enabled": False, "push_enabled": False,
            "external_channels_status": "unavailable",
            "external_channels_reason": "当前没有配置邮件、短信或推送 Provider",
            "updated_at": row["updated_at"] if row else None,
        }

    @router.put("/preferences")
    def update_preferences(payload: AlertPreferenceUpdate, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        if payload.email_enabled or payload.sms_enabled or payload.push_enabled:
            raise HTTPException(status_code=422, detail="邮件、短信和推送 Provider 尚未接入，不能启用")
        now = now_shanghai_naive()
        with SessionLocal() as session:
            session.execute(text("""
                INSERT INTO stock_alert_notification_preferences(owner_id,in_app_enabled,updated_at)
                VALUES (:owner,:enabled,:now)
                ON DUPLICATE KEY UPDATE in_app_enabled=VALUES(in_app_enabled),updated_at=VALUES(updated_at)
            """), {"owner": owner, "enabled": int(payload.in_app_enabled), "now": now})
            session.commit()
        return {"in_app_enabled": payload.in_app_enabled, "email_enabled": False,
                "sms_enabled": False, "push_enabled": False, "updated_at": now.isoformat()}

    @router.get("/events")
    def list_events(limit: int = 100, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        if isinstance(limit, bool) or not 1 <= limit <= 500:
            raise HTTPException(status_code=422, detail="limit 必须在 1 至 500 之间")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT e.id,e.rule_id,e.owner_id,e.code,e.trade_date,e.observed_price,e.target_price,
                       e.rule_version,e.condition_snapshot_json,e.observed_data_json,
                       e.is_read,e.read_at,e.created_at,r.rule_type,r.direction
                FROM stock_price_alert_events e
                JOIN stock_price_alert_rules r ON r.id=e.rule_id
                WHERE e.owner_id=:owner
                ORDER BY e.created_at DESC,e.id DESC LIMIT :limit
            """), {"owner": owner, "limit": limit}).mappings().all()
            unread = session.execute(text("""
                SELECT COUNT(*) FROM stock_price_alert_events WHERE owner_id=:owner AND is_read=0
            """), {"owner": owner}).scalar_one()
        items = []
        for row in rows:
            item = dict(row)
            item["condition_snapshot"] = _decode_json(item.pop("condition_snapshot_json"))
            item["observed_data"] = _decode_json(item.pop("observed_data_json"))
            items.append(item)
        return {"items": items, "unread_count": int(unread)}

    @router.get("/deliveries")
    def list_deliveries(limit: int = 100, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        if isinstance(limit, bool) or not 1 <= limit <= 500:
            raise HTTPException(status_code=422, detail="limit 必须在 1 至 500 之间")
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT d.id,d.event_id,d.channel,d.status,d.attempt_count,d.delivered_at,
                       d.last_error_code,d.created_at,d.updated_at,e.code,e.trade_date
                FROM stock_price_alert_deliveries d
                JOIN stock_price_alert_events e ON e.id=d.event_id AND e.owner_id=d.owner_id
                WHERE d.owner_id=:owner ORDER BY d.created_at DESC,d.id DESC LIMIT :limit
            """), {"owner": owner, "limit": limit}).mappings().all()
        return {"items": [dict(row) for row in rows],
                "supported_channels": [{"channel": "in_app", "status": "available"},
                                       {"channel": "email", "status": "unavailable"},
                                       {"channel": "sms", "status": "unavailable"},
                                       {"channel": "push", "status": "unavailable"}]}

    @router.post("/deliveries/{delivery_id}/retry")
    def retry_delivery(delivery_id: int, user: dict | None = Depends(user_dependency)):
        owner = _owner(user)
        now = now_shanghai_naive()
        with SessionLocal() as session:
            lock = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
            delivery = session.execute(text("""
                SELECT id,status,attempt_count,channel FROM stock_price_alert_deliveries
                WHERE id=:id AND owner_id=:owner
            """ + lock), {"id": delivery_id, "owner": owner}).mappings().one_or_none()
            if delivery is None:
                raise HTTPException(status_code=404, detail="投递回执不存在")
            if delivery["channel"] != "in_app" or delivery["status"] not in {"pending", "failed"}:
                raise HTTPException(status_code=409, detail="仅待处理或失败的站内投递回执可恢复")
            if int(delivery["attempt_count"]) >= 3:
                raise HTTPException(status_code=409, detail="站内投递已达到最多 3 次尝试")
            preference = session.execute(text("""
                SELECT in_app_enabled FROM stock_alert_notification_preferences WHERE owner_id=:owner
            """), {"owner": owner}).scalar_one_or_none()
            status = "delivered" if preference is None or bool(preference) else "suppressed"
            session.execute(text("""
                UPDATE stock_price_alert_deliveries
                SET status=:status,attempt_count=attempt_count+1,delivered_at=:delivered,
                    last_error_code=NULL,updated_at=:now
                WHERE id=:id AND owner_id=:owner AND status IN ('pending','failed') AND attempt_count<3
            """), {"status": status, "delivered": now if status == "delivered" else None,
                   "now": now, "id": delivery_id, "owner": owner})
            session.commit()
        return {"delivery_id": delivery_id, "status": status, "retry_attempted": True}

    @router.post("/evaluate")
    def evaluate(user: dict | None = Depends(user_dependency)):
        from ashare.data.alert_rules_v2_service import evaluate_alert_rules
        return evaluate_alert_rules(owner_id=_owner(user))

    return router
