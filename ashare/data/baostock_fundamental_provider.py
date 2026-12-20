"""Free Baostock quarterly financial-indicator provider.

Baostock publishes quarterly profitability, growth, balance-sheet and cash-flow
ratios without a Tushare token. Announcement dates are kept separately from
report periods to preserve point-in-time screening.
"""
from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from ashare.data.stock_service import normalize_stock_code
from ashare.data.tushare_fundamental_provider import upsert_financial_snapshots

SOURCE = "baostock_financial"
QUERY_METHODS = {
    "profit": "query_profit_data",
    "growth": "query_growth_data",
    "balance": "query_balance_data",
    "cash_flow": "query_cash_flow_data",
}


def _internal_code(value: str) -> str:
    raw = value.strip().lower() if isinstance(value, str) else value
    if isinstance(raw, str) and len(raw) == 6 and raw.isdigit():
        raw = ("sh" if raw[0] in "569" else "sz" if raw[0] in "0123" else "bj" if raw[0] in "48" else "") + raw
    return normalize_stock_code(raw)


def _baostock_code(code: str) -> str:
    normalized = _internal_code(code)
    return normalized[:2] + "." + normalized[2:]


def _number(row: dict, key: str, *, percent: bool = False) -> float | None:
    raw = row.get(key)
    if raw is None or str(raw).strip() in {"", "nan", "None"}:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Baostock {key} 不是有效数值") from exc
    if not pd.notna(value) or value in (float("inf"), float("-inf")):
        raise ValueError(f"Baostock {key} 不是有限数值")
    return value * 100 if percent else value


def _query_rows(client, method_name: str, code: str, year: int, quarter: int) -> list[dict]:
    method = getattr(client, method_name, None)
    if method is None:
        raise RuntimeError(f"Baostock 客户端缺少 {method_name}")
    result = method(code=code, year=year, quarter=quarter)
    if getattr(result, "error_code", "0") != "0":
        raise RuntimeError(f"Baostock {method_name} 查询失败：{getattr(result, 'error_msg', 'unknown error')}")
    fields = list(getattr(result, "fields", []) or [])
    rows = []
    while result.next():
        values = result.get_row_data()
        if len(values) != len(fields):
            raise ValueError(f"Baostock {method_name} 返回字段长度不一致")
        rows.append(dict(zip(fields, values)))
    if len(rows) > 2:
        raise ValueError(f"Baostock {method_name} 单季度返回记录超过预期")
    return rows


class BaostockFinancialIndicatorProvider:
    source = SOURCE

    def __init__(self, *, client=None):
        self._client = client
        self._owns_session = client is None

    def __enter__(self):
        if self._client is None:
            from ashare.data.baostock_provider import _SESSION_LOCK
            _SESSION_LOCK.acquire()
            self._session_lock = _SESSION_LOCK
            try:
                import baostock as bs
                self._client = bs
                login = bs.login()
                if getattr(login, "error_code", None) != "0":
                    raise RuntimeError("Baostock 登录失败")
            except Exception:
                self._client = None
                self._session_lock.release()
                self._session_lock = None
                raise
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._owns_session and self._client is not None:
            try:
                self._client.logout()
            finally:
                self._client = None
                if getattr(self, "_session_lock", None) is not None:
                    self._session_lock.release()
                    self._session_lock = None

    def fetch_stock(self, code: str, start_date: date, end_date: date) -> list[dict]:
        if type(start_date) is not date or type(end_date) is not date or start_date > end_date:
            raise ValueError("公告日期范围无效")
        if self._client is None:
            raise RuntimeError("请在 BaostockFinancialIndicatorProvider 上下文中调用 fetch_stock")
        normalized = _internal_code(code)
        provider_code = _baostock_code(normalized)
        combined: dict[tuple[date, date], dict] = {}
        for year in range(max(2007, start_date.year - 1), end_date.year + 1):
            for quarter in (1, 2, 3, 4):
                datasets = {
                    name: _query_rows(self._client, method, provider_code, year, quarter)
                    for name, method in QUERY_METHODS.items()
                }
                keyed = {}
                for name, rows in datasets.items():
                    for row in rows:
                        if row.get("code", provider_code) != provider_code:
                            raise ValueError("Baostock 返回了非请求证券代码")
                        try:
                            report_period = date.fromisoformat(row["statDate"])
                            announcement = date.fromisoformat(row["pubDate"])
                        except (KeyError, TypeError, ValueError) as exc:
                            raise ValueError("Baostock 财务数据缺少有效公告日期或报告期") from exc
                        keyed.setdefault((report_period, announcement), {})[name] = row
                for (report_period, announcement), data in keyed.items():
                    if announcement < start_date or announcement > end_date or report_period > announcement:
                        continue
                    profit = data.get("profit", {})
                    growth = data.get("growth", {})
                    balance = data.get("balance", {})
                    cash = data.get("cash_flow", {})
                    item = {
                        "code": normalized,
                        "report_period": report_period,
                        "ann_date": announcement,
                        "source": SOURCE,
                        "roe": _number(profit, "roeAvg", percent=True),
                        "debt_to_assets": _number(balance, "liabilityToAsset", percent=True),
                        "revenue_growth": None,
                        "profit_growth": _number(growth, "YOYPNI", percent=True),
                        "gross_margin": _number(profit, "gpMargin", percent=True),
                        "current_ratio": _number(balance, "currentRatio"),
                        "quick_ratio": _number(balance, "quickRatio"),
                        "operating_cashflow_to_revenue": _number(cash, "CFOToOR"),
                        "eps": _number(profit, "epsTTM"),
                        "bps": None,
                        "total_revenue": _number(profit, "MBRevenue"),
                        "net_profit_parent": _number(profit, "netProfit"),
                        "total_assets": None,
                        "total_liabilities": None,
                    }
                    if any(value is not None for key, value in item.items() if key not in {"code", "report_period", "ann_date", "source"}):
                        combined[(report_period, announcement)] = item
        return [combined[key] for key in sorted(combined)]


def refresh_stock_baostock_financial_indicators(code: str, start_date: date, end_date: date, *, provider=None) -> dict:
    if provider is None:
        with BaostockFinancialIndicatorProvider() as source:
            rows = source.fetch_stock(code, start_date, end_date)
    else:
        rows = provider.fetch_stock(code, start_date, end_date)
    saved = upsert_financial_snapshots(rows)
    return {
        "code": _internal_code(code),
        "source": SOURCE,
        "requested_announcement_period": [start_date.isoformat(), end_date.isoformat()],
        "fetched": len(rows),
        "saved": saved,
    }
