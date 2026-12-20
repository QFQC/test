"""Free Baostock historical daily price-limit provider.

Limits are calculated only for supported ordinary sessions where the historical
Baostock snapshot supplies ST state and the database supplies listing date.
IPO no-limit sessions are explicitly marked; uncertain states and unsupported special IPO sessions fail closed.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pandas as pd
from sqlalchemy import select

from ashare.data.baostock_provider import BaostockProvider
from ashare.data.daily_price_limit_service import save_daily_price_limits
from ashare.data.historical_price_limit_rules import (
    RULE_SOURCE, calculate_daily_limits, ipo_no_limit_sessions,
    ipo_special_limit_sessions,
)
from ashare.database import SessionLocal, Stock


def _trade_calendar(provider, start_date: date, end_date: date) -> list[date]:
    frame = provider.query_trade_dates(
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
    )
    if not isinstance(frame, pd.DataFrame):
        raise ValueError("Baostock 交易日历返回值不是 DataFrame")
    required = {"calendar_date", "is_trading_day"}
    if not required.issubset(frame.columns):
        raise ValueError("Baostock 交易日历缺少必要字段")
    dates = []
    for row in frame.to_dict(orient="records"):
        day = date.fromisoformat(str(row["calendar_date"])[:10])
        flag = int(row["is_trading_day"])
        if flag not in (0, 1):
            raise ValueError("Baostock 交易日历状态无效")
        if flag == 1:
            dates.append(day)
    if len(dates) != len(set(dates)):
        raise ValueError("Baostock 交易日历存在重复日期")
    return sorted(dates)


def _collect(provider, trade_date: date, *, calendar: list[date] | None = None) -> dict:
    snapshot = provider.get_daily_market_snapshot(trade_date)
    if not isinstance(snapshot, pd.DataFrame):
        raise ValueError("Baostock 全市场快照返回值不是 DataFrame")
    if snapshot.empty:
        return {"trade_date": trade_date.isoformat(), "source": RULE_SOURCE,
                "fetched": 0, "saved": 0, "skipped": {"empty_snapshot": 0}}
    required = {"code", "trade_date", "preclose", "tradestatus", "is_st"}
    missing = sorted(required - set(snapshot.columns))
    if missing:
        raise ValueError(f"Baostock 全市场快照缺少字段：{missing}")
    if snapshot["code"].duplicated().any():
        raise ValueError("Baostock 全市场快照存在重复证券代码")
    if not (snapshot["trade_date"] == trade_date).all():
        raise ValueError("Baostock 全市场快照日期与请求日期不一致")

    codes = snapshot["code"].tolist()
    with SessionLocal() as session:
        stock_rows = session.execute(
            select(Stock.code, Stock.listing_date, Stock.delisting_date, Stock.listing_status).where(Stock.code.in_(codes))
        ).all()
    stock_by_code = {row.code: row for row in stock_rows}
    listing_dates = [
        row.listing_date for row in stock_rows
        if type(row.listing_date) is date
    ]
    if not listing_dates:
        raise ValueError("缺少可验证的证券上市日期，不能计算历史涨跌停")

    if calendar is None:
        calendar = _trade_calendar(provider, min(listing_dates), trade_date)
    calendar_set = set(calendar)
    if trade_date not in calendar_set:
        raise ValueError("请求日期不是 Baostock 交易日")

    records = []
    skipped = {
        "missing_listing_date": 0,
        "missing_delisting_date": 0,
        "after_delisting_date": 0,
        "ipo_special_limit_unsupported": 0,
        "ipo_legacy_special_first_session": 0,
        "unknown_st_state": 0,
        "unsupported_board": 0,
        "invalid_previous_close": 0,
    }
    for row in snapshot.to_dict(orient="records"):
        code = row["code"]
        stock = stock_by_code.get(code)
        listing_date = stock.listing_date if stock is not None else None
        if (stock is None or stock.listing_status not in {"listed", "delisted"}
                or type(listing_date) is not date or listing_date > trade_date):
            skipped["missing_listing_date"] += 1
            continue
        if stock.listing_status == "delisted" and type(stock.delisting_date) is not date:
            skipped["missing_delisting_date"] += 1
            continue
        if type(stock.delisting_date) is date and trade_date > stock.delisting_date:
            skipped["after_delisting_date"] += 1
            continue
        sessions = [day for day in calendar if listing_date <= day <= trade_date]
        if not sessions:
            skipped["missing_listing_date"] += 1
            continue
        session_number = len(sessions)
        no_limit_sessions = ipo_no_limit_sessions(code, listing_date)
        special_limit_sessions = ipo_special_limit_sessions(code, listing_date)
        raw_status = row.get("tradestatus")
        if pd.isna(raw_status) or int(raw_status) not in (0, 1):
            skipped["unknown_st_state"] += 1
            continue
        if session_number <= no_limit_sessions:
            # These IPO sessions have no exchange price limit. The previous
            # close is stored only as a non-limit reference marker; the paper
            # matcher ignores it when security_status == "no_limit".
            try:
                reference_price = Decimal(str(row.get("preclose"))).quantize(Decimal("0.0001"))
            except Exception:
                reference_price = Decimal("0")
            if not reference_price.is_finite() or reference_price <= 0:
                skipped["invalid_previous_close"] += 1
                continue
            records.append({
                "code": code,
                "trade_date": trade_date,
                "source": RULE_SOURCE,
                "upper_limit": reference_price,
                "lower_limit": reference_price,
                "security_status": "no_limit" if int(raw_status) == 1 else "suspended",
            })
            continue
        if session_number <= no_limit_sessions + special_limit_sessions:
            skipped["ipo_special_limit_unsupported"] += 1
            if no_limit_sessions == 0 and session_number == 1:
                skipped["ipo_legacy_special_first_session"] += 1
            continue
        raw_st = row.get("is_st")
        if pd.isna(raw_st) or int(raw_st) not in (0, 1):
            skipped["unknown_st_state"] += 1
            continue
        is_st = bool(int(raw_st))
        try:
            limits = calculate_daily_limits(
                code, trade_date, row.get("preclose"), is_st=is_st,
            )
        except ValueError:
            skipped["invalid_previous_close"] += 1
            continue
        if limits is None:
            skipped["unsupported_board"] += 1
            continue
        records.append({
            "code": code,
            "trade_date": trade_date,
            "source": RULE_SOURCE,
            "upper_limit": limits[0],
            "lower_limit": limits[1],
            "security_status": "active" if int(raw_status) == 1 else "suspended",
        })

    # Paper matching requires the same-date unadjusted OHLC/trading-status snapshot.
    active_bars = snapshot[snapshot["tradestatus"].eq(1)].copy()
    if not active_bars.empty:
        from ashare.data.storage import upsert_daily_bars
        upsert_daily_bars(active_bars)

    saved = save_daily_price_limits(records) if records else {"saved": 0, "source": RULE_SOURCE}
    return {
        "trade_date": trade_date.isoformat(),
        "source": RULE_SOURCE,
        "fetched": len(snapshot),
        "saved": saved["saved"],
        "skipped": skipped,
    }


def fetch_and_store_baostock_daily_price_limits(trade_date: date, *, provider=None) -> dict:
    if type(trade_date) is not date:
        raise ValueError("trade_date 必须是纯 date")
    if provider is not None:
        return _collect(provider, trade_date)
    with BaostockProvider() as source:
        return _collect(source, trade_date)



def refresh_baostock_daily_price_limits(
    start_date: date,
    end_date: date,
    *,
    provider=None,
) -> dict:
    """Backfill every Baostock trading day in a requested historical range."""
    if type(start_date) is not date or type(end_date) is not date or start_date > end_date:
        raise ValueError("历史涨跌停刷新日期范围无效")

    def run(source):
        with SessionLocal() as session:
            listing_dates = session.scalars(
                select(Stock.listing_date).where(
                    Stock.listing_date.is_not(None),
                    Stock.code.like("sh%") | Stock.code.like("sz%"),
                )
            ).all()
        valid_listing_dates = [day for day in listing_dates if type(day) is date]
        if not valid_listing_dates:
            raise ValueError("缺少可验证的证券上市日期，不能执行历史涨跌停回填")
        calendar = _trade_calendar(source, min(valid_listing_dates), end_date)
        days = [day for day in calendar if start_date <= day <= end_date]
        results = []
        failed = []
        totals = {"fetched": 0, "saved": 0}
        skipped_totals = {}
        for day in days:
            try:
                result = _collect(source, day, calendar=calendar)
            except Exception as exc:
                failed.append({
                    "trade_date": day.isoformat(),
                    "exception_type": type(exc).__name__,
                })
                continue
            results.append(result)
            totals["fetched"] += result.get("fetched", 0)
            totals["saved"] += result.get("saved", 0)
            for key, value in result.get("skipped", {}).items():
                skipped_totals[key] = skipped_totals.get(key, 0) + value
        return {
            "source": RULE_SOURCE,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "trading_days": len(days),
            "completed_days": len(results),
            "failed_count": len(failed),
            "failed": failed[:100],
            **totals,
            "skipped": skipped_totals,
        }

    if provider is not None:
        return run(provider)
    with BaostockProvider() as source:
        return run(source)
