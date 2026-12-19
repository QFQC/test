
import math

import pandas as pd

from sqlalchemy import select, tuple_, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ashare.database import (
    DailyBar,
    DataQuality,
    get_session,
    now_shanghai_naive,
)


REQUIRED_COLUMNS = [
    "code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "source",
    "adjust_type",
]

OPTIONAL_COLUMNS = ["preclose", "turn", "tradestatus", "pct_chg", "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st"]


def _upsert_records(
    session,
    data: pd.DataFrame,
    records: list[dict],
) -> dict:
    """在当前 Session 事务中写入日线行情。"""

    codes = list(data["code"].unique())
    start_date = min(data["trade_date"])
    end_date = max(data["trade_date"])

    existing_rows = session.execute(
        select(
            DailyBar.code,
            DailyBar.trade_date,
            DailyBar.adjust_type,
            DailyBar.source,
        ).where(
            DailyBar.code.in_(codes),
            DailyBar.trade_date >= start_date,
            DailyBar.trade_date <= end_date,
            DailyBar.source.in_(
                data["source"].unique().tolist()
            ),
            DailyBar.adjust_type.in_(
                data["adjust_type"].unique().tolist()
            ),
        )
    ).all()

    existing_keys = set(existing_rows)

    inserted = sum(
        1
        for row in records
        if (
            row["code"],
            row["trade_date"],
            row["adjust_type"],
            row["source"],
        ) not in existing_keys
    )

    updated = len(records) - inserted

    dialect_name = session.get_bind().dialect.name
    if dialect_name == "sqlite":
        statement = sqlite_insert(DailyBar).values(records)
        statement = statement.on_conflict_do_update(
            index_elements=[
                "code",
                "trade_date",
                "adjust_type",
                "source",
            ],
            set_={
                "open": statement.excluded.open,
                "high": statement.excluded.high,
                "low": statement.excluded.low,
                "close": statement.excluded.close,
                "volume": statement.excluded.volume,
                "amount": statement.excluded.amount,
                "preclose": statement.excluded.preclose,
                "turn": statement.excluded.turn,
                "tradestatus": statement.excluded.tradestatus,
                "pct_chg": statement.excluded.pct_chg,
                "pe_ttm": statement.excluded.pe_ttm,
                "pb_mrq": statement.excluded.pb_mrq,
                "ps_ttm": statement.excluded.ps_ttm,
                "pcf_ncf_ttm": statement.excluded.pcf_ncf_ttm,
                "is_st": statement.excluded.is_st,
                "collected_at": statement.excluded.collected_at,
                "quality_status": "passed",
            },
        )
    elif dialect_name in {"mysql", "mariadb"}:
        from sqlalchemy.dialects.mysql import insert as mysql_insert

        statement = mysql_insert(DailyBar).values(records)
        statement = statement.on_duplicate_key_update(
            open=statement.inserted.open,
            high=statement.inserted.high,
            low=statement.inserted.low,
            close=statement.inserted.close,
            volume=statement.inserted.volume,
            amount=statement.inserted.amount,
            preclose=statement.inserted.preclose,
            turn=statement.inserted.turn,
            tradestatus=statement.inserted.tradestatus,
            pct_chg=statement.inserted.pct_chg,
            pe_ttm=statement.inserted.pe_ttm,
            pb_mrq=statement.inserted.pb_mrq,
            ps_ttm=statement.inserted.ps_ttm,
            pcf_ncf_ttm=statement.inserted.pcf_ncf_ttm,
            is_st=statement.inserted.is_st,
            collected_at=statement.inserted.collected_at,
            quality_status="passed",
        )
    else:
        raise RuntimeError(f"Unsupported database dialect for daily-bar upsert: {dialect_name}")

    session.execute(statement)

    # A passing audit describes the exact bar values that were checked. Any
    # correction/re-import makes that audit stale, so invalidate every audit
    # row for the changed identities in the same transaction. Backtests require
    # an explicit passed audit and therefore fail closed until re-audited.
    quality_keys = [
        (
            row["code"],
            row["trade_date"],
            row["source"],
            row["adjust_type"],
        )
        for row in records
    ]
    for offset in range(0, len(quality_keys), 200):
        key_chunk = quality_keys[offset:offset + 200]
        session.execute(
            update(DataQuality)
            .where(
                tuple_(
                    DataQuality.code,
                    DataQuality.trade_date,
                    DataQuality.source,
                    DataQuality.adjust_type,
                ).in_(key_chunk)
            )
            .values(
                quality_status="pending",
                checks_json=None,
                issues_json=None,
                checked_at=None,
            )
        )

    return {
        "processed": len(records),
        "inserted": inserted,
        "updated": updated,
    }


def upsert_daily_bars(
    df: pd.DataFrame,
    session=None,
) -> dict:
    """
    批量写入日线行情。

    唯一键：
    code + trade_date + adjust_type + source

    重复数据自动更新，不产生重复记录。
    """

    if df is None or df.empty:
        return {
            "processed": 0,
            "inserted": 0,
            "updated": 0,
        }

    missing = set(REQUIRED_COLUMNS) - set(df.columns)

    if missing:
        raise ValueError(
            f"行情数据缺少必要字段：{sorted(missing)}"
        )

    data = df[REQUIRED_COLUMNS].copy()
    for column in OPTIONAL_COLUMNS:
        if column not in df.columns:
            data[column] = None
            continue
        raw_values = df[column]
        parsed_values = pd.to_numeric(raw_values, errors="coerce")
        invalid_mask = (
            raw_values.notna()
            & raw_values.astype(str).str.strip().ne("")
            & parsed_values.isna()
        )
        if invalid_mask.any():
            raise ValueError(f"可选字段 {column} 包含非数字内容")
        data[column] = parsed_values

    # 标准化日期
    data["trade_date"] = pd.to_datetime(
        data["trade_date"],
        errors="coerce"
    ).dt.date

    if data["trade_date"].isna().any():
        raise ValueError("存在无效交易日期")

    # 检查唯一键重复
    identity_columns = [
        "code",
        "trade_date",
        "adjust_type",
        "source",
    ]

    if data.duplicated(identity_columns).any():
        raise ValueError("待入库数据存在重复唯一键")

    numeric_columns = [
        "open", "high", "low", "close",
        "volume", "amount",
    ]

    for column in numeric_columns:
        data[column] = pd.to_numeric(
            data[column],
            errors="coerce"
        )

        if data[column].isna().any():
            raise ValueError(
                f"字段 {column} 存在空值或非数字"
            )

        if not data[column].map(
            lambda x: math.isfinite(float(x))
        ).all():
            raise ValueError(
                f"字段 {column} 存在无穷值"
            )

    for column in OPTIONAL_COLUMNS:
        values = data[column].dropna()
        if not values.map(lambda x: math.isfinite(float(x))).all():
            raise ValueError(f"可选字段 {column} 存在无穷值")
    for column in ("tradestatus", "is_st"):
        if not data[column].dropna().isin([0, 1]).all():
            raise ValueError(f"字段 {column} 仅允许 0 或 1")
    if (data["preclose"].dropna() < 0).any():
        raise ValueError("字段 preclose 不能为负数")
    if (data["turn"].dropna() < 0).any():
        raise ValueError("字段 turn 不能为负数")

    if (data[numeric_columns] < 0).any().any():
        raise ValueError("行情数据存在负数")

    price_columns = ["open", "high", "low", "close"]

    if (data[price_columns] <= 0).any().any():
        raise ValueError("行情价格必须大于零")

    if (data["high"] < data["low"]).any():
        raise ValueError("最高价低于最低价")

    if (
        (data["high"] < data["open"])
        | (data["high"] < data["close"])
        | (data["low"] > data["open"])
        | (data["low"] > data["close"])
    ).any():
        raise ValueError("K线价格关系异常")

    for column in ["code", "source", "adjust_type"]:
        if data[column].isna().any():
            raise ValueError(f"{column} 不能有空值")

    collected_at = now_shanghai_naive()

    records = []

    for row in data.to_dict(orient="records"):
        records.append({
            "code": str(row["code"]),
            "trade_date": row["trade_date"],
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row["volume"]),
            "amount": float(row["amount"]),
            "preclose": float(row["preclose"]) if pd.notna(row["preclose"]) else None,
            "turn": float(row["turn"]) if pd.notna(row["turn"]) else None,
            "tradestatus": int(row["tradestatus"]) if pd.notna(row["tradestatus"]) else None,
            "pct_chg": float(row["pct_chg"]) if pd.notna(row["pct_chg"]) else None,
            "pe_ttm": float(row["pe_ttm"]) if pd.notna(row["pe_ttm"]) else None,
            "pb_mrq": float(row["pb_mrq"]) if pd.notna(row["pb_mrq"]) else None,
            "ps_ttm": float(row["ps_ttm"]) if pd.notna(row["ps_ttm"]) else None,
            "pcf_ncf_ttm": float(row["pcf_ncf_ttm"]) if pd.notna(row["pcf_ncf_ttm"]) else None,
            "is_st": int(row["is_st"]) if pd.notna(row["is_st"]) else None,
            "source": str(row["source"]),
            "adjust_type": str(row["adjust_type"]),
            "collected_at": collected_at,
            "quality_status": "passed",
        })

    own_session = session is None

    if own_session:
        session = get_session()

    try:
        if own_session:
            with session.begin():
                result = _upsert_records(
                    session,
                    data,
                    records,
                )
        else:
            result = _upsert_records(
                session,
                data,
                records,
            )

        return result

    finally:
        if own_session:
            session.close()
