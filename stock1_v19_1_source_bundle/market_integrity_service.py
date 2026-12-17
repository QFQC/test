from datetime import date, datetime
import math

from ashare.database import SessionLocal, DailyBar
from ashare.data.stock_service import normalize_stock_code
from ashare.data.trade_calendar_service import get_trade_days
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


def _calendar_dates(start, end, market):
    """
    获取交易日历中的开市日期。
    兼容交易日历服务返回 date 列表或字符串列表。
    """
    values = get_trade_days(
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        market=market,
    )

    dates = set()
    for value in values or []:
        if isinstance(value, dict):
            value = value.get("trade_date") or value.get("calendar_date")
        parsed = _to_date(value)
        if parsed and start <= parsed <= end:
            dates.add(parsed)

    return sorted(dates)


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

    expected_dates = _calendar_dates(start, end, market)
    calendar_available = bool(expected_dates)

    session = SessionLocal()
    try:
        rows = (
            session.query(DailyBar)
            .filter(
                DailyBar.code.in_(normalized_codes),
                DailyBar.trade_date >= start,
                DailyBar.trade_date <= end,
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
            )
            .order_by(DailyBar.code, DailyBar.trade_date, DailyBar.id)
            .all()
        )

        grouped = {code: [] for code in normalized_codes}
        for row in rows:
            grouped.setdefault(row.code, []).append(row)

        results = []

        for code in normalized_codes:
            stock_rows = grouped.get(code, [])
            date_counts = {}
            value_errors = []

            for row in stock_rows:
                trade_date = _to_date(row.trade_date)
                if trade_date:
                    date_counts[trade_date] = date_counts.get(trade_date, 0) + 1

                errors = _check_bar_values(row)
                if errors:
                    value_errors.append({
                        "trade_date": trade_date,
                        "errors": errors,
                    })

            duplicate_dates = sorted(
                trade_date
                for trade_date, count in date_counts.items()
                if count > 1
            )

            actual_dates = set(date_counts)
            missing_dates = (
                sorted(set(expected_dates) - actual_dates)
                if calendar_available else []
            )
            non_trading_dates = (
                sorted(actual_dates - set(expected_dates))
                if calendar_available else []
            )

            latest_date = max(actual_dates) if actual_dates else None
            first_date = min(actual_dates) if actual_dates else None

            if not calendar_available:
                status = "unverifiable"
            elif missing_dates or duplicate_dates or value_errors or non_trading_dates:
                status = "warning"
            else:
                status = "passed"

            results.append({
                "code": code,
                "status": status,
                "bar_count": len(stock_rows),
                "first_date": first_date,
                "latest_date": latest_date,
                "expected_trade_days": len(expected_dates),
                "actual_trade_days": len(actual_dates),
                "missing_dates": missing_dates,
                "missing_count": len(missing_dates),
                "duplicate_dates": duplicate_dates,
                "duplicate_count": len(duplicate_dates),
                "non_trading_dates": non_trading_dates,
                "non_trading_count": len(non_trading_dates),
                "value_errors": value_errors,
                "value_error_count": len(value_errors),
            })

        passed = sum(item["status"] == "passed" for item in results)
        warning = sum(item["status"] == "warning" for item in results)
        unverifiable = sum(item["status"] == "unverifiable" for item in results)

        return {
            "source": source,
            "adjust_type": adjust_type,
            "market": market,
            "start_date": start,
            "end_date": end,
            "calendar_available": calendar_available,
            "expected_trade_days": len(expected_dates),
            "total_count": len(results),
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
    )
    result["pool_id"] = pool_id
    result["pool_name"] = pool.get("name")
    return result
