
from datetime import date, datetime

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ashare.database import TradeCalendar, get_session, now_shanghai_naive


def _to_date(value):
    """将日期、datetime 或字符串转换为 date。"""
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    if value is None:
        raise ValueError("交易日期不能为空")

    return date.fromisoformat(str(value).strip())


def _to_is_open(value):
    """严格解析交易日标志。"""
    if isinstance(value, bool):
        return value

    if isinstance(value, int) and value in (0, 1):
        return bool(value)

    text = str(value).strip().lower()

    if text in ("1", "true", "yes"):
        return True

    if text in ("0", "false", "no"):
        return False

    raise ValueError(f"无效的交易日标志：{value}")


def _normalize_market(market):
    if not isinstance(market, str):
        raise ValueError("市场标识必须是字符串")
    value = market.strip().lower()

    if not value or len(value) > 10:
        raise ValueError("市场标识长度必须为 1 到 10 个字符")

    return value


def _normalize_calendar_records(
    records,
    market="CN",
    source="manual",
):
    """标准化交易日历数据。"""
    if isinstance(records, pd.DataFrame):
        rows = records.to_dict(orient="records")
    elif isinstance(records, (list, tuple)):
        rows = list(records)
    else:
        raise TypeError("records 必须是 DataFrame、list 或 tuple")

    if not rows:
        raise ValueError("交易日历数据为空，拒绝同步")

    market = _normalize_market(market)
    source = str(source).strip()

    if not source:
        raise ValueError("数据来源不能为空")

    normalized = []
    seen = set()

    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("交易日历记录必须是字典")

        raw_date = row.get(
            "trade_date",
            row.get("calendar_date"),
        )

        raw_open = row.get(
            "is_open",
            row.get("is_trading_day"),
        )

        trade_date = _to_date(raw_date)
        is_open = _to_is_open(raw_open)

        key = (market, trade_date)

        if key in seen:
            raise ValueError(f"交易日历存在重复日期：{trade_date}")

        seen.add(key)

        normalized.append({
            "market": market,
            "trade_date": trade_date,
            "is_open": is_open,
            "source": source,
            "updated_at": now_shanghai_naive(),
        })

    return normalized


def sync_trade_calendar(
    records,
    market="CN",
    source="manual",
    session=None,
):
    """批量同步交易日历，按市场和日期进行 Upsert。"""
    rows = _normalize_calendar_records(
        records,
        market=market,
        source=source,
    )

    owns_session = session is None

    if owns_session:
        session = get_session()

    try:
        def write_records():
            dialect_name = session.get_bind().dialect.name
            if dialect_name == "sqlite":
                statement = sqlite_insert(TradeCalendar).values(rows)
                statement = statement.on_conflict_do_update(
                    index_elements=[
                        TradeCalendar.market,
                        TradeCalendar.trade_date,
                    ],
                    set_={
                        "is_open": statement.excluded.is_open,
                        "source": statement.excluded.source,
                        "updated_at": statement.excluded.updated_at,
                    },
                )
            elif dialect_name in {"mysql", "mariadb"}:
                from sqlalchemy.dialects.mysql import insert as mysql_insert

                statement = mysql_insert(TradeCalendar).values(rows)
                statement = statement.on_duplicate_key_update(
                    is_open=statement.inserted.is_open,
                    source=statement.inserted.source,
                    updated_at=statement.inserted.updated_at,
                )
            else:
                raise RuntimeError(f"Unsupported database dialect for trade calendar upsert: {dialect_name}")

            session.execute(statement)

        if owns_session:
            with session.begin():
                write_records()
        else:
            write_records()

        return {
            "processed": len(rows),
            "market": rows[0]["market"],
            "start_date": min(
                row["trade_date"] for row in rows
            ),
            "end_date": max(
                row["trade_date"] for row in rows
            ),
        }

    finally:
        if owns_session:
            session.close()


def refresh_trade_calendar(
    start_date,
    end_date,
    market="CN",
):
    """通过 Baostock 获取并同步交易日历。"""
    from ashare.data.baostock_provider import BaostockProvider

    start = _to_date(start_date)
    end = _to_date(end_date)

    if start > end:
        raise ValueError("开始日期不能晚于结束日期")

    with BaostockProvider() as provider:
        frame = provider.query_trade_dates(
            start_date=start.isoformat(),
            end_date=end.isoformat(),
        )

    if frame is None or frame.empty:
        raise RuntimeError("Baostock 未返回交易日历，拒绝覆盖现有数据")

    required = {"calendar_date", "is_trading_day"}

    missing = required - set(frame.columns)

    if missing:
        raise ValueError(
            f"Baostock 交易日历缺少字段：{sorted(missing)}"
        )

    return sync_trade_calendar(
        frame,
        market=market,
        source="baostock",
    )


def is_trade_day(value, market="CN", session=None):
    """查询指定日期是否为交易日。没有记录时返回 None。"""
    trade_date = _to_date(value)
    market = _normalize_market(market)

    owns_session = session is None

    if owns_session:
        session = get_session()

    try:
        statement = select(TradeCalendar.is_open).where(
            TradeCalendar.market == market,
            TradeCalendar.trade_date == trade_date,
        )

        result = session.scalar(statement)

        if result is None:
            return None

        return bool(result)

    finally:
        if owns_session:
            session.close()


def get_trade_days(
    start_date,
    end_date,
    market="CN",
    session=None,
):
    """查询指定日期范围内的全部开市日期，包含起止边界。"""
    start = _to_date(start_date)
    end = _to_date(end_date)
    market = _normalize_market(market)

    if start > end:
        raise ValueError("开始日期不能晚于结束日期")

    owns_session = session is None

    if owns_session:
        session = get_session()

    try:
        statement = (
            select(TradeCalendar.trade_date)
            .where(
                TradeCalendar.market == market,
                TradeCalendar.trade_date >= start,
                TradeCalendar.trade_date <= end,
                TradeCalendar.is_open == 1,
            )
            .order_by(TradeCalendar.trade_date)
        )

        return list(session.scalars(statement).all())

    finally:
        if owns_session:
            session.close()


def _adjacent_trade_day(
    value,
    market,
    include_current,
    forward,
    session=None,
):
    trade_date = _to_date(value)
    market = _normalize_market(market)

    owns_session = session is None

    if owns_session:
        session = get_session()

    try:
        if forward:
            operator = (
                TradeCalendar.trade_date >= trade_date
                if include_current
                else TradeCalendar.trade_date > trade_date
            )
            ordering = TradeCalendar.trade_date.asc()
        else:
            operator = (
                TradeCalendar.trade_date <= trade_date
                if include_current
                else TradeCalendar.trade_date < trade_date
            )
            ordering = TradeCalendar.trade_date.desc()

        statement = (
            select(TradeCalendar.trade_date)
            .where(
                TradeCalendar.market == market,
                TradeCalendar.is_open == 1,
                operator,
            )
            .order_by(ordering)
            .limit(1)
        )

        return session.scalar(statement)

    finally:
        if owns_session:
            session.close()


def next_trade_day(
    value,
    market="CN",
    include_current=False,
    session=None,
):
    """查询下一个交易日。"""
    return _adjacent_trade_day(
        value,
        market,
        include_current,
        forward=True,
        session=session,
    )


def previous_trade_day(
    value,
    market="CN",
    include_current=False,
    session=None,
):
    """查询上一个交易日。"""
    return _adjacent_trade_day(
        value,
        market,
        include_current,
        forward=False,
        session=session,
    )
