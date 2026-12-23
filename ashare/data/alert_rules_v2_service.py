"""PIT- and quality-gated evaluator for configurable alert rules."""
from __future__ import annotations

import json
import math
from decimal import Decimal

from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive

FINANCIAL_FIELDS = {
    "roe", "debt_to_assets", "revenue_growth", "profit_growth", "gross_margin",
    "current_ratio", "quick_ratio", "operating_cashflow_to_revenue", "eps", "bps",
}


def _ema(values: list[float], period: int) -> float:
    if len(values) < period:
        raise ValueError("样本不足")
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _indicator_value(indicator: str, bars: list[dict]) -> float:
    closes = [float(row["close"]) for row in bars]
    if indicator.startswith("ma"):
        period = int(indicator[2:])
        if len(closes) < period:
            raise ValueError("均线样本不足")
        return sum(closes[-period:]) / period
    if indicator == "rsi14":
        if len(closes) < 15:
            raise ValueError("RSI 样本不足")
        changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [max(x, 0.0) for x in changes[-14:]]
        losses = [max(-x, 0.0) for x in changes[-14:]]
        avg_gain, avg_loss = sum(gains) / 14, sum(losses) / 14
        if avg_loss == 0:
            return 100.0 if avg_gain > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    if indicator == "macd":
        return _ema(closes, 12) - _ema(closes, 26)
    raise ValueError("指标不可用")


def _compare(value: float, operator: str, threshold: str) -> bool:
    target = float(Decimal(str(threshold)))
    if not math.isfinite(value) or not math.isfinite(target):
        raise ValueError("非有限数值")
    if operator not in {"gte", "lte"}:
        raise ValueError("比较操作符不可用")
    return value >= target if operator == "gte" else value <= target


def _market_bars(session, code: str, source: str, now) -> list[dict]:
    rows = session.execute(text("""
        SELECT b.trade_date,b.open,b.high,b.low,b.close,b.volume
        FROM daily_bars b
        WHERE b.code=:code AND b.source=:source AND b.adjust_type='none'
          AND b.trade_date<=:as_of
          AND EXISTS (
            SELECT 1 FROM data_quality q
            WHERE q.code=b.code AND q.trade_date=b.trade_date AND q.source=b.source
              AND q.adjust_type=b.adjust_type AND q.checked_at<=:checked_at
              AND q.quality_status='passed'
              AND q.id=(SELECT q2.id FROM data_quality q2
                WHERE q2.code=b.code AND q2.trade_date=b.trade_date AND q2.source=b.source
                  AND q2.adjust_type=b.adjust_type AND q2.checked_at<=:checked_at
                ORDER BY q2.checked_at DESC,q2.id DESC LIMIT 1)
          )
        ORDER BY b.trade_date DESC LIMIT 60
    """), {"code": code, "source": source, "as_of": now.date(), "checked_at": now}).mappings().all()
    bars = [dict(row) for row in rows]
    for row in bars:
        count = session.execute(text("""
            SELECT COUNT(*) FROM daily_bars
            WHERE code=:code AND source=:source AND adjust_type='none' AND trade_date=:trade_date
        """), {"code": code, "source": source, "trade_date": row["trade_date"]}).scalar_one()
        if count != 1:
            raise ValueError("同一交易日存在重复行情")
        if row["close"] is None or not math.isfinite(float(row["close"])) or float(row["close"]) <= 0:
            raise ValueError("行情收盘价无效")
    return list(reversed(bars))


def _evaluate_rule(session, rule, condition: dict, now):
    rule_type = rule["rule_type"] or "price"
    if rule_type in {"price", "indicator", "volume_price"}:
        bars = _market_bars(session, rule["code"], rule["source"], now)
        if not bars:
            raise ValueError("没有质量通过的未复权日线")
        latest = bars[-1]
        trade_date = latest["trade_date"]
        if rule_type == "price":
            threshold = condition.get("value", rule["target_price"])
            operator = condition.get("operator", "gte" if rule["direction"] == "above" else "lte")
            value = float(latest["close"])
            metric = "close"
        elif rule_type == "indicator":
            metric = condition["indicator"]
            value = _indicator_value(metric, bars)
            threshold = condition["value"]
            operator = condition["operator"]
        else:
            metric = condition["metric"]
            if metric == "volume_ratio_20":
                if len(bars) < 21 or latest["volume"] is None:
                    raise ValueError("量比需要当日及此前 20 个有效成交量样本")
                prior = [float(x["volume"]) for x in bars[-21:-1] if x["volume"] is not None]
                if len(prior) != 20 or any(not math.isfinite(x) or x <= 0 for x in prior):
                    raise ValueError("此前 20 日成交量不完整或无效")
                value = float(latest["volume"]) / (sum(prior) / 20.0)
            elif metric == "price_change_pct":
                if len(bars) < 2:
                    raise ValueError("涨跌幅缺少前一交易日")
                previous = float(bars[-2]["close"])
                value = (float(latest["close"]) / previous - 1.0) * 100.0
            else:
                raise ValueError("量价指标不可用")
            threshold = condition["value"]
            operator = condition["operator"]
        observed = {"metric": metric, "value": value, "trade_date": trade_date.isoformat(),
                    "close": str(latest["close"]), "source": rule["source"],
                    "quality_status": "passed", "adjust_type": "none"}
        return _compare(value, operator, threshold), trade_date, value, float(threshold), observed

    if rule_type == "financial":
        field = condition.get("field")
        if field not in FINANCIAL_FIELDS:
            raise ValueError("财务字段不可用")
        row = session.execute(text(f"""
            SELECT {field} AS metric_value,ann_date,report_period,source,collected_at
            FROM financial_statement_snapshots
            WHERE code=:code AND ann_date<:as_of_date AND collected_at<=:as_of_timestamp
              AND {field} IS NOT NULL
            ORDER BY ann_date DESC,report_period DESC,collected_at DESC LIMIT 1
        """), {"code": rule["code"], "as_of_date": now.date(),
               "as_of_timestamp": now}).mappings().one_or_none()
        if row is None:
            raise ValueError("没有可用的历史 PIT 财务快照")
        value = float(row["metric_value"])
        hit = _compare(value, condition["operator"], condition["value"])
        observed = {"metric": field, "value": value, "ann_date": row["ann_date"].isoformat(),
                    "report_period": row["report_period"].isoformat(), "source": row["source"],
                    "collected_at": row["collected_at"].isoformat(),
                    "pit_rule": "ann_date strictly before evaluation date; collected_at not later than evaluation"}
        return hit, row["ann_date"], value, float(condition["value"]), observed

    if rule_type in {"announcement", "corporate_action"}:
        event_type = condition["event_type"]
        row = session.execute(text("""
            SELECT id,event_type,title,published_at,available_at,effective_at,source,source_url,
                   quality_status,content_sha256,collected_at
            FROM stock_public_events
            WHERE code=:code AND event_type=:event_type AND quality_status='passed'
              AND available_at<=:now AND collected_at<=:now
            ORDER BY available_at DESC,collected_at DESC,id DESC LIMIT 1
        """), {"code": rule["code"], "event_type": event_type, "now": now}).mappings().one_or_none()
        if row is None:
            raise ValueError("没有可用的已通过记录级质量检查的事件；来源覆盖未证明，不能据此推断事件不存在")
        observed = {"event_id": row["id"], "event_type": row["event_type"], "title": row["title"],
                    "published_at": row["published_at"].isoformat(),
                    "available_at": row["available_at"].isoformat(),
                    "effective_at": row["effective_at"].isoformat() if row["effective_at"] else None,
                    "source": row["source"], "source_url": row["source_url"],
                    "quality_status": row["quality_status"], "content_sha256": row["content_sha256"],
                    "collected_at": row["collected_at"].isoformat(),
                    "coverage_status": "unattested"}
        return True, row["available_at"].date(), None, None, observed

    if rule_type == "model_signal":
        raise ValueError("当前没有符合预警契约的模型信号事件源；模型信号规则保持 unavailable")
    raise ValueError("不支持的预警规则类型")


def evaluate_alert_rules(owner_id: str | None = None) -> dict:
    now = now_shanghai_naive()
    evaluated, triggered, unavailable, expired = 0, [], [], []
    with SessionLocal() as session:
        rules = session.execute(text("""
            SELECT id,owner_id,code,direction,target_price,source,rule_type,condition_json,
                   rule_version,valid_from,valid_until,is_active
            FROM stock_price_alert_rules
            WHERE (:owner IS NULL OR owner_id=:owner) AND is_active=1
            ORDER BY id FOR UPDATE
        """), {"owner": owner_id}).mappings().all()
        preferences = session.execute(text("""
            SELECT owner_id,in_app_enabled FROM stock_alert_notification_preferences
        """)).mappings().all()
        preference_by_owner = {row["owner_id"]: bool(row["in_app_enabled"]) for row in preferences}
        for rule in rules:
            in_app_enabled = preference_by_owner.get(rule["owner_id"], True)
            evaluated += 1
            if (rule["valid_from"] and rule["valid_from"] > now.date()) or (
                rule["valid_until"] and rule["valid_until"] < now.date()
            ):
                expired.append(rule["id"])
                continue
            try:
                raw = rule["condition_json"]
                condition = json.loads(raw) if isinstance(raw, str) else (raw or {})
                if not condition and (rule["rule_type"] in {None, "price"}):
                    condition = {"operator": "gte" if rule["direction"] == "above" else "lte",
                                 "value": str(rule["target_price"])}
                hit, trade_date, observed_value, target_value, observed = _evaluate_rule(
                    session, rule, condition, now
                )
            except Exception as exc:
                unavailable.append({"rule_id": rule["id"], "reason": str(exc)[:240]})
                continue
            updated = session.execute(text("""
                UPDATE stock_price_alert_rules SET last_evaluated_date=:trade_date,updated_at=:now
                WHERE id=:id AND owner_id=:owner AND is_active=1 AND rule_version=:version
            """), {"trade_date": trade_date, "now": now, "id": rule["id"],
                   "owner": owner_id, "version": rule["rule_version"]})
            if updated.rowcount != 1:
                unavailable.append({"rule_id": rule["id"], "reason": "规则已变更，拒绝使用旧版本触发"})
                continue
            if not hit:
                continue
            event = session.execute(text("""
                INSERT IGNORE INTO stock_price_alert_events
                  (rule_id,owner_id,code,trade_date,observed_price,target_price,rule_version,
                   condition_snapshot_json,observed_data_json,created_at)
                VALUES (:rule,:owner,:code,:trade_date,:observed,:target,:version,
                        :condition,:data,:now)
            """), {
                "rule": rule["id"], "owner": owner_id, "code": rule["code"],
                "trade_date": trade_date, "observed": observed_value, "target": target_value,
                "version": rule["rule_version"],
                "condition": json.dumps(condition, ensure_ascii=False, sort_keys=True),
                "data": json.dumps(observed, ensure_ascii=False, sort_keys=True),
                "now": now,
            })
            if event.rowcount != 1:
                continue
            event_id = event.lastrowid
            delivery_status = "suppressed" if not in_app_enabled else "delivered"
            session.execute(text("""
                INSERT IGNORE INTO stock_price_alert_deliveries
                  (event_id,owner_id,channel,status,attempt_count,delivered_at,created_at,updated_at)
                VALUES (:event,:owner,'in_app',:status,1,:delivered,:now,:now)
            """), {"event": event_id, "owner": owner_id, "status": delivery_status,
                   "delivered": now if in_app_enabled else None, "now": now})
            if rule["frequency"] == "once":
                session.execute(text("""
                    UPDATE stock_price_alert_rules SET is_active=0,updated_at=:now
                    WHERE id=:id AND owner_id=:owner AND rule_version=:version
                """), {"now": now, "id": rule["id"], "owner": rule["owner_id"],
                       "version": rule["rule_version"]})
            triggered.append({
                "event_id": event_id, "rule_id": rule["id"], "owner_id": rule["owner_id"], "rule_version": rule["rule_version"],
                "code": rule["code"], "trade_date": trade_date.isoformat(),
                "delivery_channel": "in_app", "delivery_status": delivery_status,
                "observed_data": observed,
            })
        session.commit()
    return {"evaluated_rules": evaluated, "triggered": triggered,
            "unavailable_rules": unavailable, "expired_rule_ids": expired,
            "in_app_enabled": in_app_enabled, "evaluated_at": now.isoformat(),
            "external_channels": {"email": "unavailable", "sms": "unavailable", "push": "unavailable"}}
