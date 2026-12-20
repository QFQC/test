"""Persistence helpers for verified point-in-time daily price-limit snapshots."""
from datetime import date
from decimal import Decimal, InvalidOperation
from sqlalchemy import select
from ashare.database import DailyPriceLimit, SessionLocal, now_shanghai_naive

_ALLOWED = {"active", "suspended", "delisted", "unknown", "no_limit"}

def _price(value, field):
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是有限正数")
    try:
        number = Decimal(str(value)).quantize(Decimal("0.0001"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{field} 必须是有限正数") from exc
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{field} 必须是有限正数")
    return number

def save_daily_price_limits(records, *, session=None):
    """Persist sourced limits; never derive exchange limits from OHLC."""
    if not isinstance(records, (list, tuple)) or not records:
        raise ValueError("records 必须是非空列表")
    prepared, seen = [], set()
    for item in records:
        if not isinstance(item, dict):
            raise ValueError("每条记录必须是对象")
        code, source, day, status = (item.get("code"), item.get("source"), item.get("trade_date"), item.get("security_status"))
        if (not isinstance(code, str) or len(code) != 8
                or code[:2] not in {"sh", "sz", "bj"}
                or not code[2:].isdigit()):
            raise ValueError("证券代码必须是规范的交易所前缀加六位数字")
        if not isinstance(source, str) or not source.strip() or source.strip().lower() == "unknown" or len(source.strip()) > 30:
            raise ValueError("必须提供明确的涨跌停数据来源")
        source = source.strip()
        if type(day) is not date:
            raise ValueError("trade_date 必须是纯 date")
        if status not in _ALLOWED:
            raise ValueError("security_status 无效")
        upper, lower = _price(item.get("upper_limit"), "upper_limit"), _price(item.get("lower_limit"), "lower_limit")
        if lower > upper:
            raise ValueError("lower_limit 不能高于 upper_limit")
        key = (code, day, source)
        if key in seen:
            raise ValueError("records 包含重复证券/日期/来源")
        seen.add(key)
        prepared.append((key, upper, lower, status))
    own = session is None
    target = session or SessionLocal()
    try:
        def write():
            for (code, day, source), upper, lower, status in prepared:
                row = target.get(DailyPriceLimit, (code, day, source))
                if row is None:
                    target.add(DailyPriceLimit(code=code, trade_date=day, source=source, upper_limit=upper, lower_limit=lower, security_status=status, collected_at=now_shanghai_naive()))
                else:
                    row.upper_limit, row.lower_limit, row.security_status, row.collected_at = upper, lower, status, now_shanghai_naive()
            target.flush()
            return {"saved": len(prepared), "source": prepared[0][0][2]}
        if own:
            with target.begin():
                return write()
        return write()
    finally:
        if own:
            target.close()

def get_daily_price_limit(code, trade_date, *, source):
    if type(trade_date) is not date or not isinstance(source, str) or not source.strip():
        raise ValueError("trade_date 或 source 无效")
    with SessionLocal() as session:
        row = session.scalar(select(DailyPriceLimit).where(DailyPriceLimit.code == code, DailyPriceLimit.trade_date == trade_date, DailyPriceLimit.source == source.strip()))
        if row is None:
            return None
        return {"code": row.code, "trade_date": row.trade_date, "source": row.source, "upper_limit": str(row.upper_limit), "lower_limit": str(row.lower_limit), "security_status": row.security_status, "collected_at": row.collected_at}
