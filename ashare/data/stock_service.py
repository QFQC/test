from datetime import date
from sqlalchemy import update

import pandas as pd
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ashare.database import Stock, get_session, now_shanghai_naive


SOURCE = "baostock"

BASIC_COLUMNS = {
    "code", "code_name", "ipoDate", "outDate", "type", "status"
}

INDUSTRY_COLUMNS = {
    "code", "industry", "industryClassification"
}


def normalize_stock_code(value: str) -> str:
    """将 sh.600000 转为 sh600000，统一内部股票代码。"""

    if not isinstance(value, str):
        raise ValueError(f"股票代码必须是字符串：{value!r}")

    code = value.strip().lower()

    if code.startswith(("sh.", "sz.", "bj.")):
        code = code.replace(".", "", 1)

    if (
        len(code) != 8
        or code[:2] not in {"sh", "sz", "bj"}
        or not code[2:].isdigit()
    ):
        raise ValueError(f"不支持的股票代码格式：{value!r}")

    return code


def _parse_date(value, field_name):
    if value is None or pd.isna(value) or str(value).strip() == "":
        return None

    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(
            f"{field_name} 日期格式无效：{value!r}"
        ) from exc


def _infer_board(code):
    market = code[:2]
    symbol = code[2:]

    if market == "sh":
        if symbol.startswith(("688", "689")):
            return "科创板"
        if symbol.startswith(("600", "601", "603", "605")):
            return "沪市主板"

    if market == "sz":
        if symbol.startswith(("300", "301")):
            return "创业板"
        if symbol.startswith(("000", "001", "002", "003")):
            return "深市主板"

    if market == "bj":
        return "北交所"

    return "其他"


def _build_industry_map(industry_df):
    if industry_df is None:
        return {}

    if industry_df.empty:
        return {}

    missing = INDUSTRY_COLUMNS - set(industry_df.columns)
    if missing:
        raise ValueError(
            f"行业数据缺少字段：{sorted(missing)}"
        )

    result = {}

    for row in industry_df.to_dict(orient="records"):
        code = normalize_stock_code(row["code"])
        if code in result:
            raise ValueError(f"行业数据存在重复股票代码：{code}")

        industry = row["industry"]
        classification = row["industryClassification"]

        result[code] = {
            "industry": (
                str(industry).strip()
                if pd.notna(industry) and str(industry).strip()
                else None
            ),
            "industry_classification": (
                str(classification).strip()
                if pd.notna(classification)
                and str(classification).strip()
                else None
            ),
        }

    return result


def _prepare_stock_records(basic_df, industry_df=None):
    if basic_df is None or basic_df.empty:
        raise ValueError("股票基础信息为空，拒绝更新股票主表")

    missing = BASIC_COLUMNS - set(basic_df.columns)
    if missing:
        raise ValueError(
            f"股票基础信息缺少字段：{sorted(missing)}"
        )

    data = basic_df.copy()

    data["type"] = pd.to_numeric(
        data["type"], errors="coerce"
    )
    data["status"] = pd.to_numeric(
        data["status"], errors="coerce"
    )

    # 只保留普通股票，不把指数、ETF、可转债写入股票主表。
    data = data.loc[data["type"] == 1].copy()

    if data.empty:
        raise ValueError(
            "基础信息中没有 type=1 的股票，拒绝更新"
        )

    industry_map = _build_industry_map(industry_df)

    records = []
    seen_codes = set()
    updated_at = now_shanghai_naive()

    for row in data.to_dict(orient="records"):
        code = normalize_stock_code(row["code"])

        if code in seen_codes:
            raise ValueError(f"股票基础信息存在重复代码：{code}")
        seen_codes.add(code)

        name = row["code_name"]
        if pd.isna(name) or not str(name).strip():
            raise ValueError(f"股票名称为空：{code}")

        status = row["status"]
        if pd.isna(status) or float(status) not in (0.0, 1.0):
            raise ValueError(
                f"股票上市状态无效：{code}，{status!r}"
            )

        listing_date = _parse_date(
            row["ipoDate"], "ipoDate"
        )
        delisting_date = _parse_date(
            row["outDate"], "outDate"
        )

        # The provider's status and lifecycle dates must agree. Persisting a
        # delisted security without its effective date would make backtests
        # retain post-delisting bars; an active security with an outDate is
        # equally ambiguous. Reject the whole refresh rather than publishing
        # a partially trustworthy security master.
        if listing_date is None:
            raise ValueError(f"股票上市日期 ipoDate 缺失：{code}")
        if int(status) == 0 and delisting_date is None:
            raise ValueError(f"已退市股票缺少 outDate：{code}")
        if int(status) == 1 and delisting_date is not None:
            raise ValueError(f"仍上市股票却提供 outDate，状态与退市日期冲突：{code}")
        if delisting_date is not None and delisting_date < listing_date:
            raise ValueError(
                f"股票 outDate 早于 ipoDate：{code}，"
                f"ipoDate={listing_date}，outDate={delisting_date}"
            )

        industry = industry_map.get(code, {})

        records.append({
            "code": code,
            "name": str(name).strip(),
            "market": code[:2],
            "board": _infer_board(code),
            "listing_date": listing_date,
            "delisting_date": delisting_date,
            "listing_status": (
                "listed" if int(status) == 1 else "delisted"
            ),
            "source": SOURCE,
            "updated_at": updated_at,
        })

    if not records:
        raise ValueError("没有可写入的股票记录")

    return records


def sync_stock_basic(
    basic_df,
    industry_df=None,
    session=None,
):
    """
    批量更新股票主表。

    空数据、字段不完整、代码重复或关键字段错误时整批拒绝。
    不删除源数据中未出现的股票。
    """

    records = _prepare_stock_records(
        basic_df,
        industry_df,
    )

    industry_map = _build_industry_map(industry_df)

    own_session = session is None
    if own_session:
        session = get_session()

    try:
        dialect_name = session.get_bind().dialect.name
        if dialect_name == "sqlite":
            statement = sqlite_insert(Stock).values(records)
            statement = statement.on_conflict_do_update(
                index_elements=["code"],
                set_={
                    "name": statement.excluded.name,
                    "market": statement.excluded.market,
                    "board": statement.excluded.board,
                    "listing_date": statement.excluded.listing_date,
                    "delisting_date": statement.excluded.delisting_date,
                    "listing_status": statement.excluded.listing_status,
                    "source": statement.excluded.source,
                    "updated_at": statement.excluded.updated_at,
                },
            )
        elif dialect_name in {"mysql", "mariadb"}:
            from sqlalchemy.dialects.mysql import insert as mysql_insert

            statement = mysql_insert(Stock).values(records)
            statement = statement.on_duplicate_key_update(
                name=statement.inserted.name,
                market=statement.inserted.market,
                board=statement.inserted.board,
                listing_date=statement.inserted.listing_date,
                delisting_date=statement.inserted.delisting_date,
                listing_status=statement.inserted.listing_status,
                source=statement.inserted.source,
                updated_at=statement.inserted.updated_at,
            )
        else:
            raise RuntimeError(f"Unsupported database dialect for stock master upsert: {dialect_name}")

        if own_session:
            with session.begin():
                session.execute(statement)
                for code, industry in industry_map.items():
                    session.execute(
                        update(Stock)
                        .where(Stock.code == code)
                        .values(
                            industry=industry["industry"] or "",
                            industry_classification=(
                                industry["industry_classification"]
                            ),
                        )
                    )
        else:
            session.execute(statement)
            for code, industry in industry_map.items():
                session.execute(
                    update(Stock)
                    .where(Stock.code == code)
                    .values(
                        industry=industry["industry"] or "",
                        industry_classification=(
                            industry["industry_classification"]
                        ),
                    )
                )

        return {
            "processed": len(records),
            "codes": [row["code"] for row in records],
        }

    finally:
        if own_session:
            session.close()


def refresh_stock_basic():
    """
    从 Baostock 获取全量证券基础信息和行业信息后更新主表。

    本函数会发起真实数据源请求，开发和测试期间不要执行。
    """

    from ashare.data.baostock_provider import BaostockProvider

    with BaostockProvider() as provider:
        basic_df = provider.query_stock_basic()

        try:
            industry_df = provider.query_stock_industry()
        except Exception:
            # 行业源暂时不可用，不阻止基础资料更新。
            industry_df = None

    return sync_stock_basic(
        basic_df,
        industry_df=industry_df,
    )