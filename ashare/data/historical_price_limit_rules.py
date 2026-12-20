"""Effective-date A-share daily price-limit rules for supported Shanghai/Shenzhen boards.

Only ordinary continuous-limit sessions are calculated. IPO no-limit sessions,
unknown security states and unsupported board history are intentionally omitted
so the paper matcher fails closed instead of inventing a limit.
"""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")
RULE_SOURCE = "baostock_rule_v1"


def _code(value: str) -> str:
    if not isinstance(value, str) or len(value) != 8 or value[:2] not in {"sh", "sz"} or not value[2:].isdigit():
        raise ValueError("仅支持规范的沪深 A 股代码")
    return value


def _board(code: str) -> str | None:
    symbol = code[2:]
    if code.startswith("sh") and symbol.startswith("688"):
        return "star"
    if code.startswith("sz") and symbol.startswith(("300", "301")):
        return "chinext"
    if code.startswith("sh") and symbol.startswith(("600", "601", "603", "605")):
        return "main"
    if code.startswith("sz") and symbol.startswith(("000", "001", "002", "003")):
        return "main"
    return None


def limit_rate(code: str, trade_date: date, *, is_st: bool) -> Decimal | None:
    """Return the applicable regular-session limit ratio; None means unsupported."""
    _code(code)
    if type(trade_date) is not date or type(is_st) is not bool:
        raise ValueError("trade_date/is_st 类型无效")
    board = _board(code)
    if board is None:
        return None
    if board == "star":
        return Decimal("0.20")
    if board == "chinext":
        if trade_date < date(2020, 8, 24):
            return Decimal("0.05") if is_st else Decimal("0.10")
        # SZSE explicitly grandfathered these three stocks at 10% while they
        # remained in the delisting-consolidation period on reform day.
        if code in {"sz300216", "sz300156", "sz300090"}:
            return Decimal("0.10")
        return Decimal("0.20")
    # Main-board regular trading; ST risk-warning stocks remain 5%.
    return Decimal("0.05") if is_st else Decimal("0.10")


def ipo_no_limit_sessions(code: str, listing_date: date) -> int:
    """Number of initial sessions with no daily price limit under the IPO regime."""
    _code(code)
    if type(listing_date) is not date:
        raise ValueError("listing_date 必须是纯 date")
    board = _board(code)
    if board == "star":
        return 5
    if board == "chinext" and listing_date >= date(2020, 8, 24):
        return 5
    if board == "main" and listing_date >= date(2023, 4, 10):
        return 5
    return 0


def ipo_special_limit_sessions(code: str, listing_date: date) -> int:
    """Initial sessions with legacy IPO-specific limits that this engine cannot reconstruct."""
    _code(code)
    if type(listing_date) is not date:
        raise ValueError("listing_date 必须是纯 date")
    board = _board(code)
    if board in {"main", "chinext"} and ipo_no_limit_sessions(code, listing_date) == 0:
        return 1
    return 0


def calculate_daily_limits(code: str, trade_date: date, preclose, *, is_st: bool) -> tuple[Decimal, Decimal] | None:
    rate = limit_rate(code, trade_date, is_st=is_st)
    if rate is None:
        return None
    try:
        previous = Decimal(str(preclose))
    except Exception as exc:
        raise ValueError("前收盘价无效") from exc
    if not previous.is_finite() or previous <= 0:
        raise ValueError("前收盘价必须为有限正数")
    upper = (previous * (Decimal("1") + rate)).quantize(CENT, rounding=ROUND_HALF_UP)
    lower = (previous * (Decimal("1") - rate)).quantize(CENT, rounding=ROUND_HALF_UP)
    if lower <= 0 or upper <= lower:
        raise ValueError("计算得到的涨跌停价格无效")
    return upper, lower
