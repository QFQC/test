"""Industry heat aggregates backed by persisted, quality-approved unadjusted bars."""
from __future__ import annotations

from decimal import Decimal
from math import isfinite
import unicodedata

from fastapi import APIRouter, Depends

from ashare.database import DataQuality, DailyBar, SessionLocal, Stock, now_shanghai_naive


_BIDI_CONTROLS = frozenset({
    "\\u202a", "\\u202b", "\\u202d", "\\u202e", "\\u202c",
    "\\u2066", "\\u2067", "\\u2068", "\\u2069",
})


def _clean_industry_label(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if (not value
            or any(unicodedata.category(char) == "Cc" or char in _BIDI_CONTROLS
                   for char in value)):
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/market/industry-heat", tags=["market"])
    def industry_heat(user: dict = Depends(current_user_dependency), limit: int = 30):
        limit = max(1, min(int(limit), 100))
        request_as_of = now_shanghai_naive()
        session = SessionLocal()
        try:
            latest_date = (
                session.query(DailyBar.trade_date)
                .filter(
                    DailyBar.adjust_type == "none",
                    DailyBar.trade_date <= request_as_of.date(),
                )
                .order_by(DailyBar.trade_date.desc())
                .limit(1).scalar()
            )
            if latest_date is None:
                return {"trade_date": None, "status": "unavailable",
                        "items": [], "concept_heat": {"status": "unavailable",
                        "reason": "pit_concept_membership_source_unavailable", "items": []},
                        "note": "缺少不复权日线，行业热度不可用；概念热度因无 PIT 成分源明确不可用。"}

            stocks = session.query(Stock).filter(
                Stock.listing_status == "listed"
            ).all()
            stock_by_code = {row.code: row for row in stocks}
            codes = list(stock_by_code)
            bars = []
            if codes:
                bars = session.query(DailyBar).filter(
                    DailyBar.trade_date == latest_date,
                    DailyBar.adjust_type == "none",
                    DailyBar.code.in_(codes),
                ).order_by(DailyBar.code.asc(), DailyBar.id.desc()).all()

            bars_by_code = {}
            for bar in bars:
                bars_by_code.setdefault(bar.code, []).append(bar)
            latest_by_code = {code: rows[0] for code, rows in bars_by_code.items()}

            groups = {}
            missing_bar_count = max(0, len(stock_by_code) - len(latest_by_code))
            unverified = missing_bar_count
            for code, source_rows in bars_by_code.items():
                # Different providers can publish conflicting bars for the same
                # security/date. Without a configured source-priority policy,
                # do not select whichever row happened to have the largest id.
                if len(source_rows) != 1:
                    unverified += 1
                    continue
                bar = source_rows[0]
                latest_quality = session.query(DataQuality).filter(
                    DataQuality.code == code,
                    DataQuality.trade_date == latest_date,
                    DataQuality.source == bar.source,
                    DataQuality.adjust_type == "none",
                    DataQuality.checked_at <= request_as_of,
                ).order_by(
                    DataQuality.checked_at.desc(), DataQuality.id.desc(),
                ).first()
                if (bar.quality_status != "passed" or latest_quality is None
                        or latest_quality.quality_status != "passed"):
                    unverified += 1
                    continue
                stock = stock_by_code[code]
                industry = _clean_industry_label(stock.industry)
                classification = _clean_industry_label(stock.industry_classification)
                sector = industry or classification
                if not sector:
                    unverified += 1
                    continue
                try:
                    open_price = Decimal(str(bar.open))
                    high_price = Decimal(str(bar.high))
                    low_price = Decimal(str(bar.low))
                    close = Decimal(str(bar.close))
                    volume = Decimal(str(bar.volume))
                    amount = Decimal(str(bar.amount))
                    pct = Decimal(str(bar.pct_chg)) if bar.pct_chg is not None else None
                    preclose = Decimal(str(bar.preclose)) if bar.preclose is not None else None
                except Exception:
                    unverified += 1
                    continue
                prices = (open_price, high_price, low_price, close)
                if (any(not value.is_finite() or value <= 0 for value in prices)
                        or not volume.is_finite() or volume < 0
                        or not amount.is_finite() or amount < 0
                        or high_price < max(open_price, close)
                        or low_price > min(open_price, close)
                        or high_price < low_price):
                    unverified += 1
                    continue
                if pct is None:
                    if preclose is None or not preclose.is_finite() or preclose <= 0:
                        unverified += 1
                        continue
                    try:
                        pct = (close / preclose - 1) * Decimal("100")
                    except ArithmeticError:
                        unverified += 1
                        continue
                if not pct.is_finite():
                    unverified += 1
                    continue
                try:
                    pct_value = float(pct)
                except (OverflowError, TypeError, ValueError):
                    unverified += 1
                    continue
                if not isfinite(pct_value):
                    unverified += 1
                    continue
                group = groups.setdefault(sector, {
                    "industry": sector, "source_field": "industry" if industry else "industry_classification",
                    "advancing": 0, "declining": 0, "unchanged": 0,
                    "members": 0, "sum_pct_change": 0.0,
                    "constituents": [],
                })
                if group.get("invalid"):
                    unverified += 1
                    continue
                next_sum = group["sum_pct_change"] + pct_value
                if not isfinite(next_sum):
                    group["invalid"] = True
                    unverified += group["members"] + 1
                    group["members"] = 0
                    group["sum_pct_change"] = 0.0
                    continue
                group["members"] += 1
                group["sum_pct_change"] = next_sum
                group["constituents"].append({
                    "code": code,
                    "name": stock.name,
                    "pct_change": pct_value,
                })
                if pct_value > 0:
                    group["advancing"] += 1
                elif pct_value < 0:
                    group["declining"] += 1
                else:
                    group["unchanged"] += 1

            items = []
            for group in groups.values():
                members = group["members"]
                if not members or group.get("invalid"):
                    continue
                items.append({
                    "industry": group["industry"],
                    "source_field": group["source_field"],
                    "members": members,
                    "advancing": group["advancing"],
                    "declining": group["declining"],
                    "unchanged": group["unchanged"],
                    "average_pct_change": group["sum_pct_change"] / members,
                    "advance_ratio": group["advancing"] / members,
                    "constituents": sorted(
                        group["constituents"], key=lambda item: item["code"]
                    )[:100],
                    "constituents_truncated": members > 100,
                })
            items.sort(key=lambda row: (
                row["average_pct_change"], row["advance_ratio"], row["members"]
            ), reverse=True)
            return {
                "trade_date": latest_date.isoformat(),
                "status": "available" if items else "unverified",
                "items": items[:limit],
                "concept_heat": {
                    "status": "unavailable",
                    "reason": "pit_concept_membership_source_unavailable",
                    "items": [],
                    "note": "当前没有可信且带生效时间的概念成分数据源；不计算或伪造概念热度。",
                },
                "coverage": {
                    "listed_universe": len(stocks),
                    "bars_on_date": len(latest_by_code),
                    "missing_bars": missing_bar_count,
                    "verified_members": sum(row["members"] for row in items),
                    "unverified_or_unclassified": unverified,
                    "industries_covered": len(items),
                },
                "methodology": "按 Stock.industry 优先、industry_classification 兜底分组；仅使用最新交易日不复权日线且所有匹配 DataQuality 记录通过的明确上市证券；行业平均涨跌幅为成员等权平均，不代表行业指数收益。",
                "note": "未验证或未分类证券不进入行业收益计算；该接口不构造概念板块，也不将成员等权涨跌幅冒充官方行业指数。",
            }
        finally:
            session.close()

    return router
