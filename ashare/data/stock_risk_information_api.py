"""Owner-authenticated, evidence-backed stock risk information API.

Only persisted stock-master, unadjusted daily-bar and DataQuality records are
used. Unsupported risk categories are reported explicitly rather than inferred.
"""
from __future__ import annotations

from decimal import Decimal
import unicodedata

from fastapi import APIRouter, Depends, HTTPException
from ashare.database import DataQuality, DailyBar, SessionLocal, Stock, StockPublicEvent, now_shanghai_naive
from ashare.data.stock_service import normalize_stock_code


def _binary_flag(value):
    """Return a persisted 0/1 flag only for exact integer values."""
    return value if type(value) is int and value in (0, 1) else None


def _valid_provider_source(value) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    return not any(
        unicodedata.category(char) == "Cc"
        or unicodedata.bidirectional(char) in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
        for char in value
    )


def _valid_ohlc(bar) -> bool:
    try:
        open_price = Decimal(str(bar.open))
        high_price = Decimal(str(bar.high))
        low_price = Decimal(str(bar.low))
        close_price = Decimal(str(bar.close))
        volume = Decimal(str(bar.volume))
        amount = Decimal(str(bar.amount))
    except Exception:
        return False
    prices = (open_price, high_price, low_price, close_price)
    activity = (volume, amount)
    return (
        all(value.is_finite() and value > 0 for value in prices)
        and all(value.is_finite() and value >= 0 for value in activity)
        and high_price >= max(open_price, close_price)
        and low_price <= min(open_price, close_price)
        and high_price >= low_price
    )


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/stocks/{code}/risk-information", tags=["research"])
    def get_stock_risk_information(code: str, user: dict = Depends(current_user_dependency)):
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc

        request_as_of = now_shanghai_naive()
        as_of_date = request_as_of.date()
        session = SessionLocal()
        try:
            stock = session.query(Stock).filter(Stock.code == normalized).one_or_none()
            if stock is None:
                raise HTTPException(status_code=404, detail="股票不存在")

            latest_bar_date = (
                session.query(DailyBar.trade_date)
                .filter(
                    DailyBar.code == normalized,
                    DailyBar.adjust_type == "none",
                    DailyBar.trade_date <= as_of_date,
                )
                .order_by(DailyBar.trade_date.desc())
                .first()
            )
            latest_bars = []
            if latest_bar_date is not None:
                latest_bars = (
                    session.query(DailyBar)
                    .filter(
                        DailyBar.code == normalized,
                        DailyBar.adjust_type == "none",
                        DailyBar.trade_date == latest_bar_date[0],
                        DailyBar.trade_date <= as_of_date,
                    )
                    .order_by(DailyBar.id.asc())
                    .all()
                )
            # Multiple same-day provider rows are ambiguous; never select one by ID.
            bar = latest_bars[0] if len(latest_bars) == 1 else None
            quality_row = None
            if bar is not None:
                quality_row = (
                    session.query(DataQuality)
                    .filter(
                        DataQuality.code == normalized,
                        DataQuality.trade_date == bar.trade_date,
                        DataQuality.source == bar.source,
                        DataQuality.adjust_type == "none",
                        DataQuality.checked_at <= request_as_of,
                    )
                    .order_by(DataQuality.checked_at.desc(), DataQuality.id.desc())
                    .first()
                )
            quality_passed = bool(
                _valid_provider_source(bar.source)
                and quality_row is not None
                and quality_row.quality_status == "passed"
            )
            if quality_row is None:
                quality_status = "ambiguous" if len(latest_bars) > 1 else "missing"
            elif quality_row.quality_status in {"passed", "failed"}:
                source_valid = isinstance(bar.source, str) and bool(bar.source.strip())
                quality_status = quality_row.quality_status if source_valid else "invalid"
            else:
                quality_status = "invalid"

            risks = []
            status = str(stock.listing_status or "unknown").strip().lower()
            if status in {"delisted", "terminated", "退市"}:
                risks.append({"code": "delisted", "severity": "critical",
                              "status": "present", "source": "stocks.listing_status"})
            elif status in {"active", "listed", "上市"}:
                risks.append({"code": "listing_status", "severity": "info",
                              "status": "listed", "source": "stocks.listing_status"})
            else:
                risks.append({"code": "listing_status", "severity": "unknown",
                              "status": "unknown", "source": "stocks.listing_status"})

            if (bar is None or not quality_passed or bar.quality_status != "passed"
                    or not _valid_ohlc(bar)):
                risks.append({"code": "market_data_quality", "severity": "high",
                              "status": "ambiguous" if len(latest_bars) > 1 else "unverified",
                              "source": "daily_bars/data_quality"})
            else:
                st_flag = _binary_flag(bar.is_st)
                trading_flag = _binary_flag(bar.tradestatus)
                if st_flag == 1:
                    risks.append({"code": "st", "severity": "high", "status": "present",
                                  "source": "daily_bars.is_st", "trade_date": bar.trade_date.isoformat()})
                elif st_flag == 0:
                    risks.append({"code": "st", "severity": "info", "status": "not_flagged",
                                  "source": "daily_bars.is_st", "trade_date": bar.trade_date.isoformat()})
                else:
                    risks.append({"code": "st", "severity": "unknown", "status": "unknown",
                                  "source": "daily_bars.is_st", "trade_date": bar.trade_date.isoformat()})
                if trading_flag == 0:
                    risks.append({"code": "suspension", "severity": "high", "status": "present",
                                  "source": "daily_bars.tradestatus", "trade_date": bar.trade_date.isoformat()})
                elif trading_flag == 1:
                    risks.append({"code": "suspension", "severity": "info", "status": "not_flagged",
                                  "source": "daily_bars.tradestatus", "trade_date": bar.trade_date.isoformat()})
                else:
                    risks.append({"code": "suspension", "severity": "unknown", "status": "unknown",
                                  "source": "daily_bars.tradestatus", "trade_date": bar.trade_date.isoformat()})

            public_events = (
                session.query(StockPublicEvent)
                .filter(
                    StockPublicEvent.code == normalized,
                    StockPublicEvent.available_at <= request_as_of,
                    StockPublicEvent.published_at <= request_as_of,
                )
                .order_by(StockPublicEvent.published_at.desc(), StockPublicEvent.id.asc())
                .limit(20)
                .all()
            )
            # Event presence is not proof of complete market/provider coverage.
            # Keep the category incomplete even when individual source records exist.
            risks.append({
                "code": "major_abnormal_events",
                "severity": "unknown",
                "status": "no_records" if not public_events else "partial_unverified",
                "detail": (
                    "未发现已持久化的可用公告/公司行为记录；不能据此判断不存在风险。"
                    if not public_events else
                    "已读取部分公告/公司行为记录，但尚无可信来源覆盖证明，不能据此认定风险信息完整。"
                ),
                "known_events": [{
                    "event_type": item.event_type,
                    "title": item.title,
                    "summary": item.summary,
                    "published_at": item.published_at.isoformat(),
                    "available_at": item.available_at.isoformat(),
                    "effective_at": item.effective_at.isoformat() if item.effective_at else None,
                    "source": item.source,
                    "source_url": item.source_url,
                    "quality_status": item.quality_status,
                    "content_sha256": item.content_sha256,
                } for item in public_events],
            })
            return {
                "code": stock.code,
                "name": stock.name,
                "as_of": latest_bar_date[0].isoformat() if latest_bar_date is not None else None,
                "data_source": bar.source if bar is not None else None,
                "quality_status": quality_status,
                "risks": risks,
                "complete": all(item["severity"] not in {"unknown"} for item in risks),
                "disclaimer": "仅展示系统已持久化且可追溯的信息；unsupported/unknown 不代表不存在风险。",
            }
        finally:
            session.close()

    return router
