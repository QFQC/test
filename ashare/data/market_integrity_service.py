from datetime import date, datetime
import math
from datetime import timedelta

from sqlalchemy import func

from ashare.database import SessionLocal, DailyBar, Stock, TradeCalendar
from ashare.data.stock_service import normalize_stock_code
from ashare.data.stock_pool_service import get_stock_pool


DEFAULT_SOURCE = "baostock"
DEFAULT_ADJUST_TYPE = "qfq"


def _parse_date(value, field_name):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        value = value.strip()
        for fmt in ("%Y-%m-%d", "%Y%m%d"):
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                pass
    raise ValueError(f"{field_name} 必须是 YYYY-MM-DD 或 YYYYMMDD")


def _normalize_codes(codes):
    if isinstance(codes, str):
        codes = [codes]
    if not codes:
        raise ValueError("codes 不能为空")

    result = []
    seen = set()
    for value in codes:
        code = normalize_stock_code(value)
        if code not in seen:
            result.append(code)
            seen.add(code)
    return result


def _to_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d", "%Y%m%d"):
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                pass
    return None


def _finite(value):
    try:
        number = float(value)
        return math.isfinite(number)
    except (TypeError, ValueError, OverflowError):
        return False


def _calendar_snapshot(session, start, end, market):
    """读取交易日历覆盖范围和开市日期；闭市日记录也用于判断覆盖完整性。"""
    rows = (
        session.query(TradeCalendar.trade_date, TradeCalendar.is_open)
        .filter(
            func.lower(TradeCalendar.market) == str(market).strip().lower(),
            TradeCalendar.trade_date >= start,
            TradeCalendar.trade_date <= end,
        )
        .order_by(TradeCalendar.trade_date)
        .all()
    )
    calendar = {}
    for raw_date, is_open in rows:
        parsed = _to_date(raw_date)
        if parsed is not None:
            calendar[parsed] = bool(is_open)
    required_days = (end - start).days + 1
    missing_calendar_dates = [
        start + timedelta(days=offset)
        for offset in range(required_days)
        if start + timedelta(days=offset) not in calendar
    ]
    expected_dates = sorted(
        trade_date for trade_date, is_open in calendar.items() if is_open
    )
    return {
        "available": not missing_calendar_dates,
        "expected_dates": expected_dates,
        "missing_dates": missing_calendar_dates,
        "record_count": len(calendar),
        "required_days": required_days,
    }


def _check_bar_values(row):
    errors = []

    fields = ("open", "high", "low", "close", "volume", "amount")
    values = {name: getattr(row, name, None) for name in fields}

    for name, value in values.items():
        if not _finite(value):
            errors.append(f"{name} 不是有效有限数值")

    if errors:
        return errors

    open_price = float(values["open"])
    high = float(values["high"])
    low = float(values["low"])
    close = float(values["close"])
    volume = float(values["volume"])
    amount = float(values["amount"])

    if min(open_price, high, low, close) <= 0:
        errors.append("OHLC 价格必须大于 0")
    if high < low:
        errors.append("最高价低于最低价")
    if high < max(open_price, close):
        errors.append("最高价低于开盘价或收盘价")
    if low > min(open_price, close):
        errors.append("最低价高于开盘价或收盘价")
    if volume < 0:
        errors.append("成交量不能为负数")
    if amount < 0:
        errors.append("成交额不能为负数")

    return errors


def check_daily_bar_integrity(
    codes,
    start_date,
    end_date,
    source=DEFAULT_SOURCE,
    adjust_type=DEFAULT_ADJUST_TYPE,
    market="cn",
    include_details=True,
):
    """
    检查指定股票在日期范围内的行情完整性。

    检查内容：
    1. 交易日历是否可用。
    2. 交易日行情是否缺失。
    3. 是否存在同一股票同一交易日的重复记录。
    4. OHLC、成交量和成交额是否存在异常。
    5. 是否存在非交易日行情记录。

    本函数只读数据库，不写入 DataQuality 或 DailyBar。
    """
    normalized_codes = _normalize_codes(codes)
    start = _parse_date(start_date, "start_date")
    end = _parse_date(end_date, "end_date")

    if start > end:
        raise ValueError("start_date 不能晚于 end_date")

    session = SessionLocal()
    try:
        calendar = _calendar_snapshot(session, start, end, market)
        expected_dates = calendar["expected_dates"]
        calendar_available = calendar["available"]

        stock_metadata_rows = (
            session.query(
                Stock.code,
                Stock.listing_date,
                Stock.delisting_date,
                Stock.listing_status,
            )
            .filter(Stock.code.in_(normalized_codes))
            .all()
        )
        stock_metadata = {
            row.code: {
                "listing_date": _to_date(row.listing_date),
                "delisting_date": _to_date(row.delisting_date),
                "listing_status": str(row.listing_status or "").strip().lower(),
            }
            for row in stock_metadata_rows
        }

        results = []
        passed = 0
        warning = 0
        unverifiable = 0

        # Do not materialize historical ORM objects. Stream a narrow column
        # projection for one security at a time; compact mode keeps only date
        # counters and never accumulates per-row error detail.
        for code in normalized_codes:
            stock_rows = (
                session.query(
                    DailyBar.trade_date,
                    DailyBar.open,
                    DailyBar.high,
                    DailyBar.low,
                    DailyBar.close,
                    DailyBar.volume,
                    DailyBar.amount,
                )
                .filter(
                    DailyBar.code == code,
                    DailyBar.trade_date >= start,
                    DailyBar.trade_date <= end,
                    DailyBar.source == source,
                    DailyBar.adjust_type == adjust_type,
                )
                .order_by(DailyBar.trade_date, DailyBar.id)
                .yield_per(1000)
            )
            date_counts = {}
            value_errors = []
            value_error_count = 0
            bar_count = 0

            for row in stock_rows:
                bar_count += 1
                trade_date = _to_date(row.trade_date)
                if trade_date:
                    date_counts[trade_date] = date_counts.get(trade_date, 0) + 1

                errors = _check_bar_values(row)
                if errors:
                    value_error_count += 1
                    if include_details:
                        value_errors.append({
                            "trade_date": trade_date,
                            "errors": errors,
                        })

            duplicate_dates = (
                sorted(
                    trade_date
                    for trade_date, count in date_counts.items()
                    if count > 1
                )
                if include_details else []
            )
            duplicate_count = sum(
                count > 1 for count in date_counts.values()
            )
            actual_dates = set(date_counts)

            latest_date = max(actual_dates) if actual_dates else None
            first_date = min(actual_dates) if actual_dates else None

            metadata = stock_metadata.get(code)
            listing_date = metadata.get("listing_date") if metadata else None
            delisting_date = metadata.get("delisting_date") if metadata else None
            listing_status = metadata.get("listing_status", "") if metadata else ""
            lifetime_known = (
                listing_date is not None
                and (delisting_date is not None or listing_status == "listed")
            )
            if lifetime_known:
                effective_start = max(start, listing_date)
                effective_end = min(end, delisting_date or end)
                not_applicable = effective_start > effective_end
                code_expected_dates = (
                    []
                    if not_applicable
                    else [
                        value for value in expected_dates
                        if effective_start <= value <= effective_end
                    ]
                )
            else:
                not_applicable = False
                code_expected_dates = []

            expected_set = set(code_expected_dates)
            missing_set = (
                expected_set - actual_dates
                if calendar_available and lifetime_known else set()
            )
            non_trading_set = (
                actual_dates - expected_set
                if calendar_available and lifetime_known else set()
            )
            missing_count = len(missing_set)
            non_trading_count = len(non_trading_set)
            missing_dates = sorted(missing_set) if include_details else []
            non_trading_dates = sorted(non_trading_set) if include_details else []
            unverifiable_reasons = []
            if not calendar_available:
                unverifiable_reasons.append("交易日历覆盖不完整")
            if not lifetime_known:
                unverifiable_reasons.append("股票上市/退市日期信息不足")

            has_data_warnings = bool(
                duplicate_count or value_error_count
                or non_trading_count or missing_count
            )
            if has_data_warnings:
                status = "warning"
                warning += 1
            elif unverifiable_reasons:
                status = "unverifiable"
                unverifiable += 1
            else:
                status = "passed"
                passed += 1

            if include_details:
                results.append({
                    "code": code,
                    "status": status,
                    "bar_count": bar_count,
                    "first_date": first_date,
                    "latest_date": latest_date,
                    "listing_date": listing_date,
                    "delisting_date": delisting_date,
                    "not_applicable": not_applicable,
                    "unverifiable_reasons": unverifiable_reasons,
                    "expected_trade_days": len(code_expected_dates),
                    "actual_trade_days": len(actual_dates),
                    "missing_dates": missing_dates,
                    "missing_count": missing_count,
                    "duplicate_dates": duplicate_dates,
                    "duplicate_count": duplicate_count,
                    "non_trading_dates": non_trading_dates,
                    "non_trading_count": non_trading_count,
                    "value_errors": value_errors,
                    "value_error_count": value_error_count,
                })

            # The projection is fully consumed before the next security query.
            del stock_rows

        return {
            "source": source,
            "adjust_type": adjust_type,
            "market": market,
            "start_date": start,
            "end_date": end,
            "calendar_available": calendar_available,
            "calendar_record_count": calendar["record_count"],
            "calendar_required_days": calendar["required_days"],
            "calendar_missing_dates": calendar["missing_dates"],
            "expected_trade_days": len(expected_dates),
            "total_count": len(normalized_codes),
            "passed_count": passed,
            "warning_count": warning,
            "unverifiable_count": unverifiable,
            "results": results,
        }
    finally:
        session.close()


def check_stock_pool_integrity(
    pool_id,
    start_date,
    end_date,
    source=DEFAULT_SOURCE,
    adjust_type=DEFAULT_ADJUST_TYPE,
    market="cn",
    include_details=True,
):
    """检查指定股票池全部成员的行情完整性。"""
    pool = get_stock_pool(pool_id)
    if not pool:
        raise ValueError(f"股票池不存在：{pool_id}")

    stocks = pool.get("stocks", [])
    codes = [item["code"] for item in stocks if item.get("code")]

    if not codes:
        return {
            "pool_id": pool_id,
            "pool_name": pool.get("name"),
            "total_count": 0,
            "passed_count": 0,
            "warning_count": 0,
            "unverifiable_count": 0,
            "results": [],
        }

    result = check_daily_bar_integrity(
        codes=codes,
        start_date=start_date,
        end_date=end_date,
        source=source,
        adjust_type=adjust_type,
        market=market,
        include_details=include_details,
    )
    result["pool_id"] = pool_id
    result["pool_name"] = pool.get("name")
    return result
