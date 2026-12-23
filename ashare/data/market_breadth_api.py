"""Authenticated market breadth computed from persisted, quality-approved unadjusted bars."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends
from sqlalchemy import func

from ashare.database import (
    DataQuality, DailyBar, DailyPriceLimit, SessionLocal, Stock, now_shanghai_naive,
)


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/market/breadth", tags=["market"])
    def market_breadth(user: dict = Depends(current_user_dependency)):
        request_as_of = now_shanghai_naive()
        as_of_date = request_as_of.date()
        session = SessionLocal()
        try:
            latest_date = (
                session.query(func.max(DailyBar.trade_date))
                .filter(
                    DailyBar.adjust_type == "none",
                    DailyBar.trade_date <= as_of_date,
                )
                .scalar()
            )
            if latest_date is None:
                return {
                    "trade_date": None, "status": "unavailable",
                    "counts": {"advancing": 0, "declining": 0, "unchanged": 0,
                               "suspended": 0, "unverified": 0,
                               "limit_up": None, "limit_down": None},
                    "coverage": {"listed_universe": 0, "bars_on_date": 0,
                                 "quality_approved": 0, "activity_approved": 0},
                    "activity": {"status": "unavailable", "amount_total": None,
                                 "volume_total": None, "source": None,
                                 "unit": "provider_native", "security_count": None},
                    "note": "缺少不复权日线，市场广度不可用；涨跌停统计需要同日、明确来源的价格限制记录。",
                }

            listed_codes = {
                row[0] for row in session.query(Stock.code).filter(
                    Stock.listing_status == "listed"
                ).all()
            }
            bars = (
                session.query(DailyBar)
                .filter(
                    DailyBar.trade_date == latest_date,
                    DailyBar.adjust_type == "none",
                    DailyBar.code.in_(listed_codes) if listed_codes else False,
                )
                .order_by(DailyBar.code.asc(), DailyBar.id.desc())
                .all()
            )
            bars_by_code = {}
            for bar in bars:
                bars_by_code.setdefault(bar.code, []).append(bar)
            # Do not select a provider row by insertion order when multiple
            # same-day unadjusted bars exist for one security.
            latest_by_code = {
                code: rows[0] for code, rows in bars_by_code.items()
                if len(rows) == 1
            }
            ambiguous_bar_count = sum(
                1 for rows in bars_by_code.values() if len(rows) != 1
            )
            missing_bar_count = max(0, len(listed_codes) - len(bars_by_code))
            counts = {"advancing": 0, "declining": 0, "unchanged": 0,
                      "suspended": 0,
                      "unverified": missing_bar_count + ambiguous_bar_count}
            approved = 0
            activity_approved = 0
            total_amount = Decimal("0")
            total_volume = Decimal("0")
            activity_complete = missing_bar_count == 0 and ambiguous_bar_count == 0
            activity_sources = set()
            limit_up = 0
            limit_down = 0
            limit_verified = 0
            for code, bar in latest_by_code.items():
                latest_quality = session.query(DataQuality).filter(
                    DataQuality.code == code,
                    DataQuality.trade_date == latest_date,
                    DataQuality.source == bar.source,
                    DataQuality.adjust_type == "none",
                    DataQuality.checked_at <= request_as_of,
                ).order_by(
                    DataQuality.checked_at.desc(), DataQuality.id.desc(),
                ).first()
                quality_ok = (
                    isinstance(bar.source, str) and bool(bar.source.strip())
                    and bar.quality_status == "passed"
                    and latest_quality is not None
                    and latest_quality.quality_status == "passed"
                )
                if (not quality_ok or type(bar.tradestatus) is not int
                        or bar.tradestatus not in (0, 1)):
                    activity_complete = False
                    counts["unverified"] += 1
                    continue
                if bar.tradestatus == 0:
                    activity_complete = False
                    counts["suspended"] += 1
                    continue
                try:
                    close = Decimal(str(bar.close))
                    pct = Decimal(str(bar.pct_chg)) if bar.pct_chg is not None else None
                    preclose = Decimal(str(bar.preclose)) if bar.preclose is not None else None
                except Exception:
                    activity_complete = False
                    counts["unverified"] += 1
                    continue
                if not close.is_finite() or close <= 0:
                    activity_complete = False
                    counts["unverified"] += 1
                    continue
                if pct is None:
                    if preclose is None or not preclose.is_finite() or preclose <= 0:
                        activity_complete = False
                        counts["unverified"] += 1
                        continue
                    try:
                        pct = (close / preclose - 1) * Decimal("100")
                    except ArithmeticError:
                        activity_complete = False
                        counts["unverified"] += 1
                        continue
                if not pct.is_finite():
                    activity_complete = False
                    counts["unverified"] += 1
                    continue
                approved += 1
                # Aggregate only the same quality-approved, listed, active cohort.
                activity_sources.add(bar.source)
                try:
                    amount = Decimal(str(bar.amount))
                    volume = Decimal(str(bar.volume))
                except Exception:
                    activity_complete = False
                else:
                    if not amount.is_finite() or not volume.is_finite() or amount < 0 or volume < 0:
                        activity_complete = False
                    else:
                        try:
                            next_amount = total_amount + amount
                            next_volume = total_volume + volume
                        except ArithmeticError:
                            activity_complete = False
                        else:
                            activity_approved += 1
                            total_amount = next_amount
                            total_volume = next_volume
                if pct > 0:
                    counts["advancing"] += 1
                elif pct < 0:
                    counts["declining"] += 1
                else:
                    counts["unchanged"] += 1

                limits = session.query(DailyPriceLimit).filter(
                    DailyPriceLimit.code == code,
                    DailyPriceLimit.trade_date == latest_date,
                    DailyPriceLimit.security_status == "active",
                ).all()
                # Multiple provider records are not silently combined. Only a
                # single explicit provider record can establish a limit event.
                if len(limits) != 1:
                    continue
                limit = limits[0]
                try:
                    upper_limit = Decimal(str(limit.upper_limit))
                    lower_limit = Decimal(str(limit.lower_limit))
                except Exception:
                    continue
                if (not upper_limit.is_finite() or not lower_limit.is_finite()
                        or upper_limit <= 0 or lower_limit <= 0 or upper_limit < lower_limit):
                    continue
                limit_verified += 1
                if close >= upper_limit:
                    limit_up += 1
                if close <= lower_limit:
                    limit_down += 1

            return {
                "trade_date": latest_date.isoformat(),
                "status": "available" if approved else "unverified",
                "counts": {
                    **counts,
                    "limit_up": limit_up if approved > 0 and limit_verified == approved else None,
                    "limit_down": limit_down if approved > 0 and limit_verified == approved else None,
                },
                "coverage": {
                    "listed_universe": len(listed_codes),
                    "bars_on_date": len(bars_by_code),
                    "missing_bars": missing_bar_count,
                    "ambiguous_bars": ambiguous_bar_count,
                    "quality_approved": approved,
                    "price_limit_verified": limit_verified,
                    "price_limit_coverage_complete": approved > 0 and limit_verified == approved,
                    "activity_approved": activity_approved,
                },
                "activity": {
                    "status": "available" if approved and activity_complete and activity_approved == approved and len(activity_sources) == 1 else "unavailable",
                    "amount_total": str(total_amount) if approved and activity_complete and activity_approved == approved and len(activity_sources) == 1 else None,
                    "volume_total": str(total_volume) if approved and activity_complete and activity_approved == approved and len(activity_sources) == 1 else None,
                    "source": next(iter(activity_sources)) if len(activity_sources) == 1 else None,
                    "unit": "provider_native",
                    "security_count": activity_approved if activity_complete and len(activity_sources) == 1 else None,
                    "note": "仅汇总通过行情质量与数据质量门禁的上市、正常交易证券；金额和成交量沿用各行情源原始单位。若存在负值或覆盖不完整则整体不可用。",
                },
                "source_policy": {
                    "bars": "daily_bars.adjust_type=none; matching DataQuality rows must all pass",
                    "price_limits": "only a unique same-day DailyPriceLimit row with security_status=active",
                },
                "note": "仅统计最新持久化交易日的明确上市股票；停牌、缺少质量证据或涨跌幅依据的证券单独披露。涨跌停缺少唯一明确价格限制记录时不提供总数。",
            }
        finally:
            session.close()

    return router
