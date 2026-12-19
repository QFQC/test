"""Tushare historical daily price-limit provider.

The adapter only fetches source data. Persisting limits is a separate explicit
operation which cross-checks the unadjusted daily bar's trading status.
"""
import os
from datetime import date
from decimal import Decimal, InvalidOperation

import pandas as pd

SOURCE = "tushare_stk_limit"
FIELDS = ("trade_date", "ts_code", "up_limit", "down_limit")
MAX_DAILY_ROWS = 5800


def _internal_code(value):
    if not isinstance(value, str):
        raise ValueError("Tushare ts_code 必须是字符串")
    raw = value.strip().upper()
    if "." not in raw:
        raise ValueError("Tushare ts_code 缺少交易所后缀")
    symbol, exchange = raw.rsplit(".", 1)
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(exchange)
    if prefix is None or len(symbol) != 6 or not symbol.isdigit():
        raise ValueError(f"Tushare ts_code 格式无效：{value!r}")
    return prefix + symbol


def _price(value, field):
    if value is None or pd.isna(value):
        raise ValueError(f"{field} 缺少有效价格")
    try:
        result = Decimal(str(value)).quantize(Decimal("0.0001"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{field} 不是有效价格") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{field} 必须是有限正数")
    return result


class TusharePriceLimitProvider:
    """Fetch one complete trading day's A-share price limits from stk_limit."""

    source = SOURCE

    def __init__(self, *, token=None, client=None):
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

    def fetch_trade_date(self, trade_date: date) -> list[dict]:
        if type(trade_date) is not date:
            raise ValueError("trade_date 必须是纯 date")
        frame = self._client.stk_limit(
            trade_date=trade_date.strftime("%Y%m%d"),
            fields=",".join(FIELDS),
        )
        if not isinstance(frame, pd.DataFrame):
            raise ValueError("Tushare stk_limit 返回值不是 DataFrame")
        missing = sorted(set(FIELDS) - set(frame.columns))
        if missing:
            raise ValueError(f"Tushare stk_limit 缺少字段：{missing}")
        if frame.empty:
            raise ValueError(f"Tushare stk_limit 未返回 {trade_date} 的数据")
        if len(frame) > MAX_DAILY_ROWS:
            raise ValueError("Tushare 单日返回行数超过接口声明上限")
        if frame["ts_code"].duplicated().any():
            raise ValueError("Tushare stk_limit 返回重复证券代码")

        rows = []
        for item in frame.to_dict(orient="records"):
            raw_day = str(item["trade_date"]).strip()
            try:
                row_day = date.fromisoformat(
                    f"{raw_day[:4]}-{raw_day[4:6]}-{raw_day[6:8]}"
                )
            except (TypeError, ValueError) as exc:
                raise ValueError("Tushare trade_date 格式无效") from exc
            if row_day != trade_date:
                raise ValueError("Tushare 返回数据包含非请求日期")
            code = _internal_code(item["ts_code"])
            rows.append({
                "code": code,
                "trade_date": trade_date,
                "source": self.source,
                "upper_limit": _price(item["up_limit"], "up_limit"),
                "lower_limit": _price(item["down_limit"], "down_limit"),
            })
        return rows


def fetch_and_store_daily_price_limits(
    trade_date: date,
    *,
    bar_source: str,
    provider=None,
    bar_provider=None,
) -> dict:
    """Fetch limits, cross-check same-day unadjusted bars, then persist.

    A security is marked active only when its exact-source unadjusted bar says
    tradestatus=1. Missing or ambiguous status remains unknown and therefore
    cannot pass the paper-execution fail-closed gate.
    """
    from sqlalchemy import select

    from ashare.data.daily_price_limit_service import save_daily_price_limits
    from ashare.database import DailyBar, Stock, SessionLocal

    if type(trade_date) is not date:
        raise ValueError("trade_date 必须是纯 date")
    if not isinstance(bar_source, str) or not bar_source.strip():
        raise ValueError("必须明确指定未复权日线来源")
    source_provider = provider or TusharePriceLimitProvider()
    rows = source_provider.fetch_trade_date(trade_date)
    codes = [row["code"] for row in rows]

    # Daily market refresh intentionally stores qfq bars for research. Paper
    # matching requires unadjusted OHLC and trading status. Populate that
    # separate identity from Baostock's one-call all-market raw snapshot when
    # the default Baostock bar source is selected.
    raw_status_by_code = {}
    if bar_source.strip() == "baostock" and (bar_provider is not None or provider is None):
        from ashare.data.baostock_provider import BaostockProvider
        from ashare.data.storage import upsert_daily_bars

        raw_provider = bar_provider or BaostockProvider()
        with raw_provider as market_provider:
            raw_bars = market_provider.get_daily_market_snapshot(trade_date)
        if raw_bars is not None and not raw_bars.empty:
            raw_bars = raw_bars[raw_bars["code"].isin(codes)].copy()
            for raw in raw_bars[["code", "tradestatus"]].itertuples(index=False):
                if raw.tradestatus == 0:
                    raw_status_by_code[raw.code] = "suspended"
                elif raw.tradestatus == 1:
                    raw_status_by_code[raw.code] = "active"
            active_bars = raw_bars[raw_bars["tradestatus"] == 1].copy()
            if not active_bars.empty:
                upsert_daily_bars(active_bars)

    with SessionLocal() as session:
        stocks = set(session.scalars(
            select(Stock.code).where(Stock.code.in_(codes))
        ).all())
        bars = session.scalars(select(DailyBar).where(
            DailyBar.code.in_(codes),
            DailyBar.trade_date == trade_date,
            DailyBar.source == bar_source.strip(),
            DailyBar.adjust_type == "none",
        )).all()
        status_by_code = dict(raw_status_by_code)
        for bar in bars:
            if bar.code in status_by_code:
                continue
            if bar.tradestatus == 1:
                status_by_code[bar.code] = "active"
            elif bar.tradestatus == 0:
                status_by_code[bar.code] = "suspended"

    prepared = []
    skipped_non_stock = 0
    for row in rows:
        if row["code"] not in stocks:
            skipped_non_stock += 1
            continue
        prepared.append({
            **row,
            "security_status": status_by_code.get(row["code"], "unknown"),
        })
    if not prepared:
        raise ValueError("没有可持久化的 A 股涨跌停记录；请核对股票主数据和行情来源")
    saved = save_daily_price_limits(prepared)
    return {
        "trade_date": trade_date.isoformat(),
        "source": source_provider.source,
        "bar_source": bar_source.strip(),
        "fetched": len(rows),
        "saved": saved["saved"],
        "skipped_non_stock": skipped_non_stock,
        "unknown_status": sum(row["security_status"] == "unknown" for row in prepared),
    }
