"""Tushare Pro daily money-flow ingestion with explicit provider semantics."""
from __future__ import annotations

import math
import os
from datetime import date
from typing import Any

import pandas as pd

from ashare.data.stock_service import normalize_stock_code
from ashare.database import SessionLocal, StockMoneyFlow, now_shanghai_naive

SOURCE = "tushare_moneyflow"
FIELD_MAP = {
    "buy_small_amount": "buy_sm_amount",
    "sell_small_amount": "sell_sm_amount",
    "buy_medium_amount": "buy_md_amount",
    "sell_medium_amount": "sell_md_amount",
    "buy_large_amount": "buy_lg_amount",
    "sell_large_amount": "sell_lg_amount",
    "buy_extra_large_amount": "buy_elg_amount",
    "sell_extra_large_amount": "sell_elg_amount",
    "net_amount": "net_mf_amount",
}
FIELDS = ("ts_code", "trade_date", *FIELD_MAP.values())
MAX_ROWS = 4000


def _normalize_code(code: str) -> str:
    value = code.strip().lower() if isinstance(code, str) else code
    if isinstance(value, str) and len(value) == 6 and value.isdigit():
        prefix = "sh" if value[0] in "569" else "sz" if value[0] in "0123" else "bj" if value[0] in "48" else ""
        if prefix:
            value = prefix + value
    return normalize_stock_code(value)


def _provider_code(code: str) -> str:
    normalized = _normalize_code(code)
    return normalized[2:] + "." + normalized[:2].upper()


def _parse_trade_date(value: Any) -> date:
    raw = "" if value is None or pd.isna(value) else str(value).strip()
    if len(raw) != 8 or not raw.isdigit():
        raise ValueError("Tushare trade_date 必须是 YYYYMMDD 格式")
    try:
        return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
    except ValueError as exc:
        raise ValueError("Tushare trade_date 日期无效") from exc


def _finite_number(value: Any, field: str) -> float | None:
    if value is None or pd.isna(value) or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Tushare {field} 不是有效数值") from exc
    if not math.isfinite(number):
        raise ValueError(f"Tushare {field} 不是有限数值")
    return number


class TushareMoneyFlowProvider:
    """Fetch official Tushare Pro moneyflow fields; no Baostock volume proxy."""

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
                raise RuntimeError("缺少可选依赖 tushare，请安装 requirements-market-data.txt") from exc
            self._client = ts.pro_api(self._token)

    def fetch_stock(self, code: str, start_date: date, end_date: date) -> list[dict]:
        if type(start_date) is not date or type(end_date) is not date or start_date > end_date:
            raise ValueError("资金流日期范围无效")
        normalized = _normalize_code(code)
        frame = self._client.moneyflow(
            ts_code=_provider_code(normalized),
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
            fields=",".join(FIELDS),
        )
        if not isinstance(frame, pd.DataFrame):
            raise ValueError("Tushare moneyflow 返回值不是 DataFrame")
        missing = sorted(set(FIELDS) - set(frame.columns))
        if missing:
            raise ValueError(f"Tushare moneyflow 缺少字段：{missing}")
        if len(frame) > MAX_ROWS:
            raise ValueError("Tushare 单只股票资金流记录超过安全上限")
        rows = []
        seen = set()
        for raw in frame.to_dict(orient="records"):
            returned_code = str(raw["ts_code"]).strip().upper()
            if returned_code != _provider_code(normalized):
                raise ValueError("Tushare 返回了非请求证券代码")
            trade_date = _parse_trade_date(raw["trade_date"])
            if trade_date < start_date or trade_date > end_date:
                raise ValueError("Tushare 返回交易日期超出请求范围")
            if trade_date in seen:
                raise ValueError("Tushare 资金流存在重复交易日期")
            seen.add(trade_date)
            item = {
                "code": normalized,
                "trade_date": trade_date,
                "source": self.source,
            }
            for target, source_field in FIELD_MAP.items():
                item[target] = _finite_number(raw[source_field], source_field)
            if all(item[field] is None for field in FIELD_MAP):
                continue
            rows.append(item)
        return rows


def upsert_money_flow_rows(rows: list[dict], *, session=None) -> int:
    if not rows:
        return 0
    required = {"code", "trade_date", "source", *FIELD_MAP}
    prepared = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or required - set(row):
            raise ValueError("资金流记录字段不完整")
        code = _normalize_code(row["code"])
        trade_date = row["trade_date"]
        if type(trade_date) is not date:
            raise ValueError("资金流 trade_date 必须是纯 date")
        if row["source"] != SOURCE:
            raise ValueError("资金流来源标识无效")
        identity = (code, trade_date, SOURCE)
        if identity in seen:
            raise ValueError("资金流批次包含重复记录")
        seen.add(identity)
        item = {**row, "code": code, "source": SOURCE, "collected_at": now_shanghai_naive()}
        for field in FIELD_MAP:
            item[field] = _finite_number(item[field], field)
        prepared.append(item)

    own_session = session is None
    db = session or SessionLocal()
    try:
        dialect = db.get_bind().dialect.name
        if dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
            statement = insert(StockMoneyFlow).values(prepared)
            statement = statement.on_conflict_do_update(
                index_elements=["code", "trade_date", "source"],
                set_={name: getattr(statement.excluded, name) for name in (*FIELD_MAP, "collected_at")},
            )
        elif dialect in {"mysql", "mariadb"}:
            from sqlalchemy.dialects.mysql import insert
            statement = insert(StockMoneyFlow).values(prepared)
            statement = statement.on_duplicate_key_update(
                **{name: getattr(statement.inserted, name) for name in (*FIELD_MAP, "collected_at")}
            )
        else:
            raise RuntimeError(f"不支持的资金流数据库方言：{dialect}")
        if own_session:
            with db.begin():
                db.execute(statement)
        else:
            db.execute(statement)
        return len(prepared)
    finally:
        if own_session:
            db.close()


def refresh_stock_money_flow(code: str, start_date: date, end_date: date, *, provider=None) -> dict:
    source = provider or TushareMoneyFlowProvider()
    rows = source.fetch_stock(code, start_date, end_date)
    saved = upsert_money_flow_rows(rows)
    return {
        "code": _normalize_code(code),
        "source": source.source,
        "provider_metric": "Tushare Pro moneyflow: buy/sell tier amount and net_mf_amount use CNY 10,000 units; net_mf_amount is the provider's L2 active-order net value, not the sum of tier differences",
        "requested_period": [start_date.isoformat(), end_date.isoformat()],
        "fetched": len(rows),
        "saved": saved,
    }
