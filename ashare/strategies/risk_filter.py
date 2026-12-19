import math

import numpy as np
import pandas as pd


DEFAULT_MIN_LISTING_DAYS = 60


def _validate_min_listing_days(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("min_listing_days 必须是非负整数")


def _is_missing(value):
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _truthy(value):
    if _is_missing(value):
        return False

    if isinstance(value, str):
        return value.strip().lower() in (
            "1", "true", "yes", "y", "是", "停牌"
        )

    return bool(value)


def _number(value):
    if isinstance(value, (bool, np.bool_)):
        return None
    try:
        result = float(value)
        if not math.isfinite(result):
            return None
        return result
    except (TypeError, ValueError):
        return None


def check_tradeability(
    row,
    min_listing_days=DEFAULT_MIN_LISTING_DAYS,
    signal_date=None,
):
    """
    检查单只股票是否满足基本交易条件。

    可识别字段：
        listing_status
        is_st / risk_warning
        tradestatus / is_trading / paused
        close / high / low
        upper_limit / lower_limit
        listing_date

    缺少点时 ST 或交易状态会直接拒绝；其他不可用检查会在 checks 中标记。
    """
    _validate_min_listing_days(min_listing_days)
    reasons = []
    checks = {}

    listing_status = row.get("listing_status")
    if not _is_missing(listing_status):
        checks["listing_status"] = True
        if str(listing_status).strip().lower() != "listed":
            reasons.append("非正常上市状态")
    else:
        checks["listing_status"] = False

    st_value = row.get("is_st")
    if _is_missing(st_value):
        st_value = row.get("risk_warning")
    if not _is_missing(st_value):
        checks["risk_warning"] = True
        if _truthy(st_value):
            reasons.append("风险警示股票")
    else:
        checks["risk_warning"] = False
        reasons.append("缺少有效点时 ST/风险警示状态数据")

    raw_tradestatus = row.get("tradestatus") if "tradestatus" in row.index else None
    if "tradestatus" in row.index and not _is_missing(raw_tradestatus):
        tradestatus = _number(raw_tradestatus)
        if tradestatus not in (0, 1):
            checks["trading_status"] = False
            reasons.append("交易状态值无效")
        else:
            checks["trading_status"] = True
            if tradestatus == 0:
                reasons.append("停牌或非交易状态")
    elif "paused" in row.index and not _is_missing(row.get("paused")):
        checks["trading_status"] = True
        if _truthy(row.get("paused")):
            reasons.append("停牌")
    elif "is_trading" in row.index and not _is_missing(row.get("is_trading")):
        checks["trading_status"] = True
        if not _truthy(row.get("is_trading")):
            reasons.append("非交易状态")
    else:
        checks["trading_status"] = False
        reasons.append("缺少有效交易状态数据")

    upper_limit = _number(row.get("upper_limit"))
    lower_limit = _number(row.get("lower_limit"))
    close = _number(row.get("close"))

    if upper_limit is not None and close is not None:
        checks["upper_limit"] = True
        if close >= upper_limit:
            reasons.append("收盘价触及涨停价")
    else:
        checks["upper_limit"] = False

    if lower_limit is not None and close is not None:
        checks["lower_limit"] = True
        if close <= lower_limit:
            reasons.append("收盘价触及跌停价")
    else:
        checks["lower_limit"] = False

    listing_date = row.get("listing_date")

    if not _is_missing(listing_date) and signal_date is not None:
        listing_date = pd.to_datetime(
            listing_date, errors="coerce"
        )
        if pd.notna(listing_date):
            checks["listing_age"] = True
            days = (
                pd.Timestamp(signal_date) - listing_date
            ).days

            if days < min_listing_days:
                reasons.append("上市时间不足")
        else:
            checks["listing_age"] = False
    else:
        checks["listing_age"] = False

    return {
        "eligible": not reasons,
        "reasons": reasons,
        "checks": checks,
    }


def filter_tradeable_stocks(
    data,
    min_listing_days=DEFAULT_MIN_LISTING_DAYS,
    signal_date=None,
):
    """批量过滤，并返回通过数据和被拒绝明细。"""
    if not isinstance(data, pd.DataFrame):
        raise TypeError("data 必须是 DataFrame")

    if data.empty:
        return data.copy(), []

    if "code" not in data.columns:
        raise ValueError("行情数据缺少 code")

    _validate_min_listing_days(min_listing_days)

    accepted_positions = []
    rejected = []

    for position, (_, row) in enumerate(data.iterrows()):
        result = check_tradeability(
            row,
            min_listing_days=min_listing_days,
            signal_date=signal_date,
        )

        if result["eligible"]:
            accepted_positions.append(position)
        else:
            rejected.append({
                "code": row["code"],
                "reasons": result["reasons"],
                "checks": result["checks"],
            })

    return data.iloc[accepted_positions].copy(), rejected
