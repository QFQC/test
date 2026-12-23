"""Authenticated market-index overview backed only by quality-approved persisted bars."""
from __future__ import annotations

from fastapi import APIRouter, Depends
import unicodedata
from sqlalchemy import and_

from ashare.database import DataQuality, DailyBar, SessionLocal, now_shanghai_naive


# Explicitly scoped benchmark universe; no fuzzy code/name matching.
INDEX_UNIVERSE = (
    ("sh000001", "上证指数", "SSE Composite"),
    ("sz399001", "深证成指", "SZSE Component"),
    ("sz399006", "创业板指", "ChiNext"),
)


def _valid_provider_source(value) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    return not any(
        unicodedata.category(char) == "Cc"
        or unicodedata.bidirectional(char) in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
        for char in value
    )


def _finite_market_number(value) -> bool:
    """Reject booleans and non-finite values in persisted market numerics."""
    from math import isfinite

    if isinstance(value, bool) or value is None:
        return False
    try:
        return isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/market/indices", tags=["market"])
    def market_indices(user: dict = Depends(current_user_dependency)):
        request_as_of = now_shanghai_naive()
        as_of_date = request_as_of.date()
        session = SessionLocal()
        try:
            items = []
            for code, name, english_name in INDEX_UNIVERSE:
                latest_index_date = (
                    session.query(DailyBar.trade_date)
                    .filter(
                        DailyBar.code == code,
                        DailyBar.adjust_type == "none",
                        DailyBar.trade_date <= as_of_date,
                    )
                    .order_by(DailyBar.trade_date.desc())
                    .limit(1).scalar()
                )
                if latest_index_date is None:
                    items.append({
                        "code": code, "name": name, "english_name": english_name,
                        "status": "unavailable", "reason": "missing_daily_bar",
                    })
                    continue

                same_day_bars = (
                    session.query(DailyBar)
                    .filter(
                        DailyBar.code == code,
                        DailyBar.adjust_type == "none",
                        DailyBar.trade_date == latest_index_date,
                    )
                    .order_by(DailyBar.id.desc())
                    .all()
                )
                if len(same_day_bars) != 1:
                    items.append({
                        "code": code, "name": name, "english_name": english_name,
                        "status": "unverified", "trade_date": latest_index_date.isoformat(),
                        "reason": "ambiguous_same_day_provider_bars",
                    })
                    continue
                bar = same_day_bars[0]

                latest_quality = (
                    session.query(DataQuality)
                    .filter(
                        DataQuality.code == code,
                        DataQuality.trade_date == bar.trade_date,
                        DataQuality.source == bar.source,
                        DataQuality.adjust_type == "none",
                        DataQuality.checked_at <= request_as_of,
                    )
                    .order_by(DataQuality.checked_at.desc(), DataQuality.id.desc())
                    .first()
                )
                quality_ok = (
                    _valid_provider_source(bar.source)
                    and bar.quality_status == "passed"
                    and latest_quality is not None
                    and latest_quality.quality_status == "passed"
                )
                if not quality_ok:
                    items.append({
                        "code": code, "name": name, "english_name": english_name,
                        "status": "unverified", "trade_date": bar.trade_date.isoformat(),
                        "source": bar.source,
                        "reason": "quality_missing_or_failed",
                    })
                    continue

                from math import isfinite
                numeric_values = (bar.close, bar.open, bar.high, bar.low, bar.volume, bar.amount)
                try:
                    numeric_valid = (
                        all(_finite_market_number(value) for value in numeric_values)
                        and (bar.preclose is None or (
                            _finite_market_number(bar.preclose) and float(bar.preclose) > 0
                        ))
                    )
                    numeric_valid = (
                        numeric_valid
                        and all(float(value) > 0 for value in (
                            bar.close, bar.open, bar.high, bar.low
                        ))
                        and float(bar.volume) >= 0 and float(bar.amount) >= 0
                        and float(bar.high) >= max(float(bar.open), float(bar.close))
                        and float(bar.low) <= min(float(bar.open), float(bar.close))
                        and float(bar.high) >= float(bar.low)
                    )
                except (TypeError, ValueError, OverflowError):
                    numeric_valid = False
                pct_change = bar.pct_chg
                if pct_change is not None:
                    try:
                        if not _finite_market_number(pct_change):
                            numeric_valid = False
                    except (TypeError, ValueError, OverflowError):
                        numeric_valid = False
                if pct_change is None and numeric_valid and bar.preclose is not None:
                    try:
                        if not isfinite(float(bar.preclose)) or float(bar.preclose) <= 0:
                            numeric_valid = False
                        else:
                            pct_change = (float(bar.close) / float(bar.preclose) - 1.0) * 100.0
                            if not isfinite(float(pct_change)):
                                numeric_valid = False
                    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
                        numeric_valid = False
                if not numeric_valid:
                    items.append({
                        "code": code, "name": name, "english_name": english_name,
                        "status": "unverified", "trade_date": bar.trade_date.isoformat(),
                        "source": bar.source, "reason": "invalid_numeric_market_data",
                    })
                    continue
                items.append({
                    "code": code, "name": name, "english_name": english_name,
                    "status": "available", "trade_date": bar.trade_date.isoformat(),
                    "source": bar.source, "adjust_type": bar.adjust_type,
                    "open": bar.open, "high": bar.high, "low": bar.low,
                    "close": bar.close, "volume": bar.volume, "amount": bar.amount,
                    "pct_change": pct_change, "quality_status": "passed",
                })

            available_dates = [item["trade_date"] for item in items if item.get("trade_date")]
            return {
                "items": items,
                "as_of": max(available_dates) if available_dates else None,
                "available_count": sum(item["status"] == "available" for item in items),
                "unavailable_count": sum(item["status"] != "available" for item in items),
                "note": "仅返回持久化的不复权指数日线；缺失或质量未通过的数据不会被补造。",
            }
        finally:
            session.close()

    return router
