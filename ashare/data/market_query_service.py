from datetime import date, datetime
import math

import pandas as pd

from ashare.database import SessionLocal, DailyBar, DataQuality
from ashare.data.stock_service import normalize_stock_code


DEFAULT_SOURCE = "baostock"
DEFAULT_ADJUST_TYPE = "qfq"

BAR_COLUMNS = [
    "code", "trade_date", "open", "high", "low", "close",
    "volume", "amount", "preclose", "turn", "tradestatus", "pct_chg",
    "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st",
    "source", "adjust_type",
]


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


def _bar_to_dict(row):
    return {
        "code": row.code,
        "trade_date": row.trade_date,
        "open": row.open,
        "high": row.high,
        "low": row.low,
        "close": row.close,
        "volume": row.volume,
        "amount": row.amount,
        "preclose": row.preclose,
        "turn": row.turn,
        "tradestatus": row.tradestatus,
        "pct_chg": row.pct_chg,
        "pe_ttm": row.pe_ttm,
        "pb_mrq": row.pb_mrq,
        "ps_ttm": row.ps_ttm,
        "pcf_ncf_ttm": row.pcf_ncf_ttm,
        "is_st": row.is_st,
        "source": row.source,
        "adjust_type": row.adjust_type,
    }


def get_daily_bars(
    codes,
    start_date=None,
    end_date=None,
    source=DEFAULT_SOURCE,
    adjust_type=DEFAULT_ADJUST_TYPE,
    as_dataframe=True,
    exclude_failed_quality=False,
):
    """
    查询日线行情。

    codes: 单个代码或代码列表，接受 sh600000 / sh.600000。
    start_date/end_date: 可选，支持 YYYY-MM-DD / YYYYMMDD。
    source/adjust_type: 默认 baostock/qfq。
    as_dataframe: True 返回 DataFrame，否则返回字典列表。
    exclude_failed_quality: 研究查询仅保留明确通过质量审计的行情及估值快照。
    """
    normalized_codes = _normalize_codes(codes)

    start = _parse_date(start_date, "start_date") if start_date else None
    end = _parse_date(end_date, "end_date") if end_date else None

    if start and end and start > end:
        raise ValueError("start_date 不能晚于 end_date")

    session = SessionLocal()
    try:
        query = session.query(DailyBar).filter(
            DailyBar.code.in_(normalized_codes),
            DailyBar.source == source,
            DailyBar.adjust_type == adjust_type,
        )

        if start:
            query = query.filter(DailyBar.trade_date >= start)
        if end:
            query = query.filter(DailyBar.trade_date <= end)
        if exclude_failed_quality:
            passed_quality = session.query(DataQuality.id).filter(
                DataQuality.code == DailyBar.code,
                DataQuality.trade_date == DailyBar.trade_date,
                DataQuality.source == DailyBar.source,
                DataQuality.adjust_type == DailyBar.adjust_type,
                DataQuality.quality_status == "passed",
            ).exists()
            non_passing_quality = session.query(DataQuality.id).filter(
                DataQuality.code == DailyBar.code,
                DataQuality.trade_date == DailyBar.trade_date,
                DataQuality.source == DailyBar.source,
                DataQuality.adjust_type == DailyBar.adjust_type,
                DataQuality.quality_status != "passed",
            ).exists()
            query = query.filter(passed_quality, ~non_passing_quality)

        rows = query.order_by(
            DailyBar.code.asc(),
            DailyBar.trade_date.asc(),
        ).all()

        records = [_bar_to_dict(row) for row in rows]
        if adjust_type != "none" and records:
            valuation_query = session.query(DailyBar).filter(
                DailyBar.code.in_(normalized_codes),
                DailyBar.source == source,
                DailyBar.adjust_type == "none",
            )
            if start:
                valuation_query = valuation_query.filter(DailyBar.trade_date >= start)
            if end:
                valuation_query = valuation_query.filter(DailyBar.trade_date <= end)
            if exclude_failed_quality:
                passed_valuation = session.query(DataQuality.id).filter(
                    DataQuality.code == DailyBar.code,
                    DataQuality.trade_date == DailyBar.trade_date,
                    DataQuality.source == DailyBar.source,
                    DataQuality.adjust_type == DailyBar.adjust_type,
                    DataQuality.quality_status == "passed",
                ).exists()
                non_passing_valuation = session.query(DataQuality.id).filter(
                    DataQuality.code == DailyBar.code,
                    DataQuality.trade_date == DailyBar.trade_date,
                    DataQuality.source == DailyBar.source,
                    DataQuality.adjust_type == DailyBar.adjust_type,
                    DataQuality.quality_status != "passed",
                ).exists()
                valuation_query = valuation_query.filter(
                    passed_valuation, ~non_passing_valuation
                )
            valuation_rows = valuation_query.all()
            valuation_map = {
                (row.code, row.trade_date): row
                for row in valuation_rows
            }
            valuation_fields = (
                "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st"
            )
            for record in records:
                snapshot = valuation_map.get(
                    (record["code"], record["trade_date"])
                )
                if snapshot is None:
                    continue
                for field in valuation_fields:
                    if record[field] is None:
                        record[field] = getattr(snapshot, field)

        if not as_dataframe:
            return records

        return pd.DataFrame(records, columns=BAR_COLUMNS)
    finally:
        session.close()


def get_latest_daily_bar_date(
    code,
    source=DEFAULT_SOURCE,
    adjust_type=DEFAULT_ADJUST_TYPE,
):
    """获取单只股票指定数据源和复权类型的最新行情日期。"""
    normalized_code = normalize_stock_code(code)

    session = SessionLocal()
    try:
        return (
            session.query(DailyBar.trade_date)
            .filter(
                DailyBar.code == normalized_code,
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
            )
            .order_by(DailyBar.trade_date.desc())
            .limit(1)
            .scalar()
        )
    finally:
        session.close()


def get_daily_bar_coverage(
    codes,
    source=DEFAULT_SOURCE,
    adjust_type=DEFAULT_ADJUST_TYPE,
):
    """
    批量获取行情覆盖范围。
    返回每只股票的首个日期、最新日期和记录数。
    """
    normalized_codes = _normalize_codes(codes)

    session = SessionLocal()
    try:
        rows = (
            session.query(
                DailyBar.code,
                # 使用 SQL 聚合，避免将全部历史行情加载到内存
                __import__("sqlalchemy").func.min(DailyBar.trade_date),
                __import__("sqlalchemy").func.max(DailyBar.trade_date),
                __import__("sqlalchemy").func.count(DailyBar.id),
            )
            .filter(
                DailyBar.code.in_(normalized_codes),
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
            )
            .group_by(DailyBar.code)
            .all()
        )

        coverage = {
            row[0]: {
                "first_date": row[1],
                "latest_date": row[2],
                "bar_count": int(row[3]),
            }
            for row in rows
        }

        return {
            code: coverage.get(
                code,
                {
                    "first_date": None,
                    "latest_date": None,
                    "bar_count": 0,
                },
            )
            for code in normalized_codes
        }
    finally:
        session.close()


def get_latest_daily_bar_dates(
    codes,
    source=DEFAULT_SOURCE,
    adjust_type=DEFAULT_ADJUST_TYPE,
):
    """批量获取每只股票的最新行情日期。"""
    coverage = get_daily_bar_coverage(
        codes,
        source=source,
        adjust_type=adjust_type,
    )
    return {
        code: item["latest_date"]
        for code, item in coverage.items()
    }


def get_daily_bar_count(
    codes,
    start_date=None,
    end_date=None,
    source=DEFAULT_SOURCE,
    adjust_type=DEFAULT_ADJUST_TYPE,
):
    """统计指定范围内每只股票的行情记录数。"""
    normalized_codes = _normalize_codes(codes)

    start = _parse_date(start_date, "start_date") if start_date else None
    end = _parse_date(end_date, "end_date") if end_date else None

    if start and end and start > end:
        raise ValueError("start_date 不能晚于 end_date")

    session = SessionLocal()
    try:
        query = (
            session.query(
                DailyBar.code,
                __import__("sqlalchemy").func.count(DailyBar.id),
            )
            .filter(
                DailyBar.code.in_(normalized_codes),
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
            )
        )

        if start:
            query = query.filter(DailyBar.trade_date >= start)
        if end:
            query = query.filter(DailyBar.trade_date <= end)

        rows = query.group_by(DailyBar.code).all()
        counts = {row[0]: int(row[1]) for row in rows}

        return {code: counts.get(code, 0) for code in normalized_codes}
    finally:
        session.close()
