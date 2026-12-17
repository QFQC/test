"""A-share daily price-limit helpers.

Rules are deliberately conservative. Exchange rule changes and special listing
periods must be supplied/verified by the caller; unknown cases return None.
"""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP


@dataclass(frozen=True)
class PriceLimit:
    upper: float | None
    lower: float | None
    rate: float | None
    verified: bool
    reason: str = ""


def _as_date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _round_cent(value):
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def daily_limit_rate(board, is_st=False):
    text = str(board or "").strip().lower()
    if any(k in text for k in ("科创", "star", "688")):
        return 0.20
    if any(k in text for k in ("创业", "chinext", "300", "301")):
        return 0.20
    if any(k in text for k in ("北交", "beijing", "bj", "8", "4")):
        return 0.30
    if any(k in text for k in ("主板", "main", "sh", "sz", "沪", "深")):
        return 0.05 if is_st else 0.10
    return None


def calculate_price_limit(
    previous_close,
    board,
    is_st=False,
    listing_date=None,
    trade_date=None,
    listing_trading_days=None,
    explicit_upper=None,
    explicit_lower=None,
):
    """Return price limits or an unverified result.

    `listing_trading_days` should be the count of exchange trading sessions
    since listing, starting at 1 on the first listing session. New-listing
    exemptions are not inferred from calendar-day differences.
    """
    if explicit_upper is not None and explicit_lower is not None:
        up, down = float(explicit_upper), float(explicit_lower)
        if up > 0 and down > 0 and up >= down:
            return PriceLimit(up, down, None, True, "使用行情源提供的涨跌停价")
    if previous_close is None or float(previous_close) <= 0:
        return PriceLimit(None, None, None, False, "缺少有效前收盘价")
    if listing_trading_days is not None and int(listing_trading_days) <= 5:
        return PriceLimit(None, None, None, False, "上市初期无常规涨跌幅限制，需专门撮合规则")
    text_board = str(board or "").strip().lower()
    is_main_board = any(k in text_board for k in ("主板", "main", "sh", "sz", "沪", "深"))
    if is_main_board and is_st is None:
        return PriceLimit(None, None, None, False, "缺少历史 ST 状态，主板涨跌停比例无法可靠确定")
    rate = daily_limit_rate(board, is_st=bool(is_st))
    if rate is None:
        return PriceLimit(None, None, None, False, "无法识别证券板块，不能推断涨跌幅")
    previous_close = float(previous_close)
    return PriceLimit(
        _round_cent(previous_close * (1 + rate)),
        _round_cent(previous_close * (1 - rate)),
        rate,
        True,
        "按板块常规涨跌幅估算；需核实 ST/风险警示及制度变更",
    )
