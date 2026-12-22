"""Industry heat aggregates backed by persisted, quality-approved unadjusted bars."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from ashare.database import DataQuality, DailyBar, SessionLocal, Stock


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/market/industry-heat", tags=["market"])
    def industry_heat(user: dict = Depends(current_user_dependency), limit: int = 30):
        limit = max(1, min(int(limit), 100))
        session = SessionLocal()
        try:
            latest_date = (
                session.query(DailyBar.trade_date)
                .filter(DailyBar.adjust_type == "none")
                .order_by(DailyBar.trade_date.desc())
                .limit(1).scalar()
            )
            if latest_date is None:
                return {"trade_date": None, "status": "unavailable",
                        "items": [], "note": "缺少不复权日线，行业热度不可用。"}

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

            latest_by_code = {}
            for bar in bars:
                latest_by_code.setdefault(bar.code, bar)

            groups = {}
            unverified = 0
            for code, bar in latest_by_code.items():
                quality_rows = session.query(DataQuality).filter(
                    DataQuality.code == code,
                    DataQuality.trade_date == latest_date,
                    DataQuality.source == bar.source,
                    DataQuality.adjust_type == "none",
                ).all()
                if (bar.quality_status != "passed" or not quality_rows
                        or any(row.quality_status != "passed" for row in quality_rows)):
                    unverified += 1
                    continue
                stock = stock_by_code[code]
                industry = (stock.industry or "").strip()
                classification = (stock.industry_classification or "").strip()
                sector = industry or classification
                if not sector:
                    unverified += 1
                    continue
                pct = bar.pct_chg
                if pct is None:
                    if bar.preclose is None or bar.preclose <= 0:
                        unverified += 1
                        continue
                    pct = (bar.close / bar.preclose - 1.0) * 100.0
                group = groups.setdefault(sector, {
                    "industry": sector, "source_field": "industry" if industry else "industry_classification",
                    "advancing": 0, "declining": 0, "unchanged": 0,
                    "members": 0, "sum_pct_change": 0.0,
                })
                group["members"] += 1
                group["sum_pct_change"] += float(pct)
                if pct > 0:
                    group["advancing"] += 1
                elif pct < 0:
                    group["declining"] += 1
                else:
                    group["unchanged"] += 1

            items = []
            for group in groups.values():
                members = group["members"]
                items.append({
                    "industry": group["industry"],
                    "source_field": group["source_field"],
                    "members": members,
                    "advancing": group["advancing"],
                    "declining": group["declining"],
                    "unchanged": group["unchanged"],
                    "average_pct_change": group["sum_pct_change"] / members,
                    "advance_ratio": group["advancing"] / members,
                })
            items.sort(key=lambda row: (
                row["average_pct_change"], row["advance_ratio"], row["members"]
            ), reverse=True)
            return {
                "trade_date": latest_date.isoformat(),
                "status": "available" if items else "unverified",
                "items": items[:limit],
                "coverage": {
                    "listed_universe": len(stocks),
                    "bars_on_date": len(latest_by_code),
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
