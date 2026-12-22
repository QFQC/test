"""Shared idempotent evaluation service for user price threshold rules."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive


def evaluate_price_alert_rules(owner_id: str | None = None) -> dict:
    """Evaluate active rules for one owner, or all owners for the scheduler."""
    evaluated = 0
    triggered = []
    unavailable = []
    now = now_shanghai_naive()
    with SessionLocal() as session:
        rules = session.execute(text("""
            SELECT id,owner_id,code,direction,target_price,source
            FROM stock_price_alert_rules
            WHERE is_active=1 AND (:owner IS NULL OR owner_id=:owner)
            ORDER BY id
        """), {"owner": owner_id}).mappings().all()
        for rule in rules:
            evaluated += 1
            bar = session.execute(text("""
                SELECT b.trade_date,b.close,
                       (SELECT COUNT(*) FROM daily_bars duplicate_bar
                        WHERE duplicate_bar.code=b.code
                          AND duplicate_bar.source=b.source
                          AND duplicate_bar.adjust_type=b.adjust_type
                          AND duplicate_bar.trade_date=b.trade_date) AS matching_bar_count
                FROM daily_bars b
                WHERE b.code=:code AND b.source=:source AND b.adjust_type='none'
                  AND b.trade_date<=:as_of_date
                  AND b.trade_date=(SELECT MAX(x.trade_date) FROM daily_bars x
                    WHERE x.code=b.code AND x.source=b.source
                      AND x.adjust_type=b.adjust_type AND x.trade_date<=:as_of_date)
                  AND EXISTS (SELECT 1 FROM data_quality q
                    WHERE q.code=b.code AND q.trade_date=b.trade_date
                      AND q.source=b.source AND q.adjust_type=b.adjust_type
                      AND q.quality_status='passed'
                      AND q.id=(SELECT q2.id FROM data_quality q2
                        WHERE q2.code=b.code AND q2.trade_date=b.trade_date
                          AND q2.source=b.source AND q2.adjust_type=b.adjust_type
                        ORDER BY q2.checked_at DESC,q2.id DESC LIMIT 1))
                LIMIT 1
            """), {"code": rule["code"], "source": rule["source"], "as_of_date": now.date()}).mappings().one_or_none()
            if bar is None or bar["matching_bar_count"] != 1:
                # Duplicate same-source/same-adjustment bars are ambiguous
                # evidence; never select an arbitrary close for alerting.
                unavailable.append(rule["id"])
                continue
            try:
                close = Decimal(str(bar["close"]))
                target = Decimal(str(rule["target_price"]))
            except Exception:
                unavailable.append(rule["id"])
                continue
            if (not close.is_finite() or close <= 0
                    or not target.is_finite() or target <= 0):
                unavailable.append(rule["id"])
                continue
            direction = rule.get("direction") if hasattr(rule, "get") else rule["direction"]
            if direction not in {"above", "below"}:
                unavailable.append(rule["id"])
                continue
            hit = close >= target if direction == "above" else close <= target
            updated = session.execute(text("""
                UPDATE stock_price_alert_rules
                SET last_evaluated_date=:trade_date,updated_at=:now
                WHERE id=:id AND owner_id=:owner AND is_active=1
                  AND code=:code AND direction=:direction
                  AND target_price=:target AND source=:source
            """), {"trade_date": bar["trade_date"], "now": now,
                   "id": rule["id"], "owner": rule["owner_id"],
                   "code": rule["code"], "direction": direction,
                   "target": rule["target_price"], "source": rule["source"]})
            # A rule may be disabled or removed after the initial SELECT.
            # Never emit an event from that stale in-memory snapshot.
            if updated.rowcount != 1 or not hit:
                continue
            result = session.execute(text("""
                INSERT IGNORE INTO stock_price_alert_events
                    (rule_id,owner_id,code,trade_date,observed_price,target_price,created_at)
                VALUES (:rule,:owner,:code,:trade_date,:observed,:target,:now)
            """), {"rule": rule["id"], "owner": rule["owner_id"],
                   "code": rule["code"], "trade_date": bar["trade_date"],
                   "observed": str(close), "target": str(target), "now": now})
            if result.rowcount == 1:
                triggered.append({
                    "rule_id": rule["id"], "owner_id": rule["owner_id"],
                    "code": rule["code"], "trade_date": bar["trade_date"].isoformat(),
                    "observed_price": str(close), "target_price": str(target),
                    "direction": rule["direction"],
                })
        session.commit()
    return {
        "triggered": triggered,
        "unavailable_rule_ids": unavailable,
        "evaluated_rules": evaluated,
        "evaluated_at": now.isoformat(),
    }
