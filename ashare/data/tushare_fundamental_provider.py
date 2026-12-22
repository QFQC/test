"""Tushare financial-indicator ingestion with point-in-time announcement dates."""
from __future__ import annotations

import os
from datetime import date
from typing import Any

import pandas as pd
from sqlalchemy import select

from ashare.data.stock_service import normalize_stock_code
from ashare.database import FinancialStatementSnapshot, SessionLocal, now_shanghai_naive

SOURCE = "tushare_fina_indicator"
ALLOWED_SOURCES = {SOURCE, "baostock_financial"}
FIELD_MAP = {
    "roe": "roe",
    "debt_to_assets": "debt_to_assets",
    "revenue_growth": "or_yoy",
    "profit_growth": "netprofit_yoy",
    "gross_margin": "grossprofit_margin",
    "current_ratio": "current_ratio",
    "quick_ratio": "quick_ratio",
    "operating_cashflow_to_revenue": "ocf_to_or",
    "eps": "eps",
    "bps": "bps",
    "total_revenue": "total_revenue",
    "net_profit_parent": "n_income_attr_p",
    "total_assets": "total_assets",
    "total_liabilities": "total_liab",
}
FIELDS = ("ts_code", "ann_date", "end_date", *FIELD_MAP.values())
MAX_REPORT_ROWS = 240


def _normalize_code(code: str) -> str:
    value = code.strip().lower() if isinstance(code, str) else code
    if isinstance(value, str) and len(value) == 6 and value.isdigit():
        prefix = "sh" if value[0] in "569" else "sz" if value[0] in "0123" else "bj" if value[0] in "48" else ""
        if prefix:
            value = prefix + value
    return normalize_stock_code(value)


def _tushare_code(code: str) -> str:
    normalized = _normalize_code(code)
    return normalized[2:] + "." + normalized[:2].upper()


def _parse_yyyymmdd(value: Any, field: str) -> date:
    raw = "" if value is None or pd.isna(value) else str(value).strip()
    if len(raw) != 8 or not raw.isdigit():
        raise ValueError(f"Tushare {field} 必须是 YYYYMMDD 格式")
    try:
        return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
    except ValueError as exc:
        raise ValueError(f"Tushare {field} 日期无效") from exc


def _finite_number(value: Any, field: str) -> float | None:
    if value is None or pd.isna(value) or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Tushare {field} 不是有效数值") from exc
    if not pd.notna(number) or number in (float("inf"), float("-inf")):
        raise ValueError(f"Tushare {field} 不是有限数值")
    return number


class TushareFinancialIndicatorProvider:
    """Fetch one stock's published financial indicators from Tushare Pro."""

    source = SOURCE

    def __init__(self, *, token: str | None = None, client=None):
        self._token = token or os.getenv("TUSHARE_TOKEN")
        self._client = client
        if self._client is None:
            if not self._token:
                raise ValueError("必须通过 TUSHARE_TOKEN 配置 Tushare Token")
            try:
                import tushare as ts
            except ImportError as exc:
                raise RuntimeError(
                    "缺少可选依赖 tushare，请安装 requirements-market-data.txt"
                ) from exc
            self._client = ts.pro_api(self._token)

    def fetch_stock(self, code: str, start_date: date, end_date: date) -> list[dict]:
        if type(start_date) is not date or type(end_date) is not date or start_date > end_date:
            raise ValueError("公告日期范围无效")
        normalized = _normalize_code(code)
        frame = self._client.fina_indicator(
            ts_code=_tushare_code(normalized),
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
            fields=",".join(FIELDS),
        )
        if not isinstance(frame, pd.DataFrame):
            raise ValueError("Tushare fina_indicator 返回值不是 DataFrame")
        missing = sorted(set(FIELDS) - set(frame.columns))
        if missing:
            raise ValueError(f"Tushare fina_indicator 缺少字段：{missing}")
        if len(frame) > MAX_REPORT_ROWS:
            raise ValueError("Tushare 单只股票财务指标记录超过安全上限")
        rows: list[dict] = []
        seen: set[tuple[date, date]] = set()
        for raw in frame.to_dict(orient="records"):
            returned_code = str(raw["ts_code"]).strip().upper()
            if returned_code != _tushare_code(normalized):
                raise ValueError("Tushare 返回了非请求证券代码")
            ann_date = _parse_yyyymmdd(raw["ann_date"], "ann_date")
            report_period = _parse_yyyymmdd(raw["end_date"], "end_date")
            if ann_date < start_date or ann_date > end_date:
                raise ValueError("Tushare 返回公告日期超出请求范围")
            if report_period > ann_date:
                raise ValueError("财报期末日期晚于公告日期，记录无效")
            identity = (report_period, ann_date)
            if identity in seen:
                raise ValueError("Tushare 财务指标存在重复报告期和公告日期")
            seen.add(identity)
            item = {
                "code": normalized,
                "report_period": report_period,
                "ann_date": ann_date,
                "source": self.source,
            }
            for target, source_field in FIELD_MAP.items():
                item[target] = _finite_number(raw[source_field], source_field)
            if all(item[name] is None for name in FIELD_MAP):
                continue
            rows.append(item)
        return rows


def upsert_financial_snapshots(rows: list[dict], *, session=None) -> int:
    if not rows:
        return 0
    required = {"code", "report_period", "ann_date", "source", *FIELD_MAP}
    prepared = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or required - set(row):
            raise ValueError("财务指标记录字段不完整")
        code = _normalize_code(row["code"])
        report_period = row["report_period"]
        ann_date = row["ann_date"]
        if type(report_period) is not date or type(ann_date) is not date or ann_date < report_period:
            raise ValueError("财务指标报告期或公告日期无效")
        if row["source"] not in ALLOWED_SOURCES:
            raise ValueError("财务指标来源标识无效")
        key = (code, report_period, ann_date, row["source"])
        if key in seen:
            raise ValueError("财务指标批次包含重复记录")
        seen.add(key)
        record = {**row, "code": code, "collected_at": now_shanghai_naive()}
        for name in FIELD_MAP:
            record[name] = _finite_number(record[name], name)
        prepared.append(record)

    own_session = session is None
    db = session or SessionLocal()
    try:
        dialect = db.get_bind().dialect.name
        if dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
            statement = insert(FinancialStatementSnapshot).values(prepared)
            statement = statement.on_conflict_do_update(
                index_elements=["code", "report_period", "ann_date", "source"],
                set_={name: getattr(statement.excluded, name) for name in (*FIELD_MAP, "collected_at")},
            )
        elif dialect in {"mysql", "mariadb"}:
            from sqlalchemy.dialects.mysql import insert
            statement = insert(FinancialStatementSnapshot).values(prepared)
            statement = statement.on_duplicate_key_update(
                **{name: getattr(statement.inserted, name) for name in (*FIELD_MAP, "collected_at")}
            )
        else:
            raise RuntimeError(f"不支持的财务指标数据库方言：{dialect}")
        if own_session:
            with db.begin():
                db.execute(statement)
        else:
            db.execute(statement)
        return len(prepared)
    finally:
        if own_session:
            db.close()


def refresh_stock_financial_indicators(
    code: str,
    start_date: date,
    end_date: date,
    *,
    provider: TushareFinancialIndicatorProvider | None = None,
) -> dict:
    source = provider or TushareFinancialIndicatorProvider()
    rows = source.fetch_stock(code, start_date, end_date)
    saved = upsert_financial_snapshots(rows)
    return {
        "code": _normalize_code(code),
        "source": source.source,
        "requested_announcement_period": [start_date.isoformat(), end_date.isoformat()],
        "fetched": len(rows),
        "saved": saved,
    }


def get_fundamental_snapshot(code: str, as_of_date: date, *, source: str | None = None) -> dict | None:
    if type(as_of_date) is not date:
        raise ValueError("as_of_date 必须是纯 date")
    normalized = _normalize_code(code)
    with SessionLocal() as session:
        statement = select(FinancialStatementSnapshot).where(
            FinancialStatementSnapshot.code == normalized,
            # Date-only announcement timestamps cannot prove same-day
            # pre-close availability; use strictly earlier announcements.
            FinancialStatementSnapshot.ann_date < as_of_date,
        )
        if source is not None:
            statement = statement.where(FinancialStatementSnapshot.source == source)
        else:
            statement = statement.where(FinancialStatementSnapshot.source.in_(ALLOWED_SOURCES))
        row = session.scalar(
            statement.order_by(
                FinancialStatementSnapshot.report_period.desc(),
                FinancialStatementSnapshot.ann_date.desc(),
                # Prefer the no-token Baostock feed when both providers have
                # the same report period and publication date.
                FinancialStatementSnapshot.source.asc(),
            ).limit(1)
        )
        if row is None:
            return None
        return {
            "code": row.code,
            "report_period": row.report_period.isoformat(),
            "ann_date": row.ann_date.isoformat(),
            "source": row.source,
            "collected_at": row.collected_at.isoformat() if row.collected_at else None,
            **{name: getattr(row, name) for name in FIELD_MAP},
        }
