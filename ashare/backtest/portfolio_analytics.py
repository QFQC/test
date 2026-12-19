"""Portfolio exposure, concentration and realized-trade attribution utilities."""
from __future__ import annotations

from datetime import date
import math
from pathlib import Path
from io import BytesIO
from numbers import Real

import numpy as np
import pandas as pd

from .models import BacktestError


def load_industry_map(path, codes, start_date, end_date, *, source_bytes=None):
    """Load point-in-time industry membership from CSV.

    Required: code, industry. Optional: effective_from, effective_to.
    If effective dates are omitted, the mapping is treated as static and a
    warning is emitted by the caller because historical classification drift
    cannot be reconstructed.
    """
    if not path:
        return None
    source = Path(path).expanduser()
    # A captured immutable byte snapshot is authoritative for this backtest;
    # the original path may disappear after snapshot capture.
    if source_bytes is None and not source.is_file():
        raise BacktestError(f"找不到行业分类文件：{source}")
    try:
        frame = pd.read_csv(BytesIO(source_bytes) if source_bytes is not None else source, dtype={"code": "string", "industry": "string"})
    except Exception as exc:
        raise BacktestError(f"读取行业分类 CSV 失败：{exc}") from exc
    required = {"code", "industry"}
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"行业分类文件缺少字段：{sorted(missing)}")
    frame["code"] = frame["code"].astype("string").str.strip()
    frame["industry"] = frame["industry"].astype("string").str.strip()
    if frame["code"].isna().any() or frame["code"].eq("").any():
        raise BacktestError("行业分类 code 存在空值")
    if frame["industry"].isna().any() or frame["industry"].eq("").any():
        raise BacktestError("行业分类 industry 存在空值")
    has_from = "effective_from" in frame.columns
    has_to = "effective_to" in frame.columns
    if has_from != has_to:
        raise BacktestError("行业分类 effective_from 与 effective_to 必须同时提供")
    if has_from:
        frame["effective_from"] = pd.to_datetime(frame["effective_from"], errors="coerce")
        frame["effective_to"] = pd.to_datetime(frame["effective_to"], errors="coerce")
        if frame["effective_from"].isna().any() or frame["effective_to"].isna().any():
            raise BacktestError("行业分类有效期存在无效日期")
        if (frame["effective_from"] > frame["effective_to"]).any():
            raise BacktestError("行业分类 effective_from 不能晚于 effective_to")
    else:
        frame["effective_from"] = pd.Timestamp("1900-01-01")
        frame["effective_to"] = pd.Timestamp("2999-12-31")
        frame.attrs["static_mapping"] = True
    frame = frame[frame["code"].isin(set(codes))].copy()
    frame = frame[
        (frame["effective_to"].dt.date >= start_date)
        & (frame["effective_from"].dt.date <= end_date)
    ].copy()
    frame = frame.sort_values(["code", "effective_from", "effective_to"])
    for code, group in frame.groupby("code"):
        previous_end = None
        for row in group.itertuples():
            begin, finish = row.effective_from.date(), row.effective_to.date()
            if previous_end is not None and begin <= previous_end:
                raise BacktestError(f"行业分类有效期重叠：{code}")
            previous_end = finish
    return frame.reset_index(drop=True)


def industry_on_day(frame, code, day):
    if frame is None:
        return "未分类"
    rows = frame[
        (frame["code"] == str(code))
        & (frame["effective_from"].dt.date <= day)
        & (frame["effective_to"].dt.date >= day)
    ]
    if rows.empty:
        return "未分类"
    return str(rows.iloc[-1]["industry"])


def estimate_annualized_volatility(history, lookback=20):
    """Estimate annualized close-to-close volatility using only supplied history."""
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback <= 0:
        raise ValueError("lookback 必须是正整数")
    result = {}
    if history is None or history.empty:
        return result
    for code, group in history.groupby("code"):
        ordered = group.sort_values("trade_date")
        if ordered["trade_date"].duplicated().any():
            raise ValueError(f"{code} 波动率历史包含重复交易日期")
        raw_closes = ordered["close"]
        # A float NaN in an object-typed input is an explicitly observed
        # invalid value; pandas' inferred float NaN represents a missing close.
        # Infinities are invalid regardless of dtype. None/NA remain missing.
        object_typed = pd.api.types.is_object_dtype(raw_closes.dtype)

        def is_invalid_non_finite(value):
            if value is None or value is pd.NA:
                return False
            if isinstance(value, (float, np.floating)):
                number = float(value)
                return math.isinf(number) or (object_typed and math.isnan(number))
            return False

        non_finite_observed = raw_closes.map(is_invalid_non_finite)
        if non_finite_observed.any():
            raise ValueError(f"{code} 波动率历史包含非有限收盘价")
        boolean_mask = raw_closes.map(lambda value: isinstance(value, (bool, np.bool_)))
        if boolean_mask.any():
            raise ValueError(f"{code} 波动率收盘价不能是布尔值")
        closes = pd.to_numeric(raw_closes, errors="coerce")
        invalid = raw_closes.notna() & closes.isna()
        if invalid.any():
            raise ValueError(f"{code} 波动率历史包含非数值收盘价")
        closes = closes.dropna().astype(float)
        if not closes.map(math.isfinite).all() or (closes <= 0).any():
            raise ValueError(f"{code} 波动率收盘价必须是有限正数")
        returns = closes.pct_change(fill_method=None).dropna().tail(lookback)
        if len(returns) >= max(5, min(lookback, 10)):
            value = float(returns.std(ddof=1) * math.sqrt(252))
            if not math.isfinite(value):
                raise ValueError(f"{code} 年化波动率超出有限数值范围")
            if value > 0:
                result[str(code)] = value
    return result


def _finite_number(value, name, *, minimum=None):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} 必须是有限数值")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是有限数值") from exc
    if not math.isfinite(number) or (minimum is not None and number < minimum):
        raise ValueError(f"{name} 必须是有限数值且不小于 {minimum}")
    return number


def _checked_add(total, value, name):
    result = total + value
    if not math.isfinite(result):
        raise ValueError(f"{name} 累计值超出有限数值范围")
    return result


def _checked_ratio(numerator, denominator, name):
    result = numerator / denominator
    if not math.isfinite(result):
        raise ValueError(f"{name} 超出有限数值范围")
    return result


def build_daily_risk_snapshot(trade_date, valuation, positions, industry_lookup):
    equity = _finite_number(valuation["equity"], "组合权益", minimum=0.0)
    if equity <= 0:
        raise ValueError("组合权益必须大于 0")
    cash = _finite_number(valuation["cash"], "现金", minimum=0.0)
    industry_values = {}
    position_values = []
    for position in positions:
        code = position.get("code")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("持仓证券代码必须是非空字符串")
        value = _finite_number(position.get("market_value", 0.0), f"{code} 持仓市值", minimum=0.0)
        industry = industry_lookup(code, trade_date)
        industry_values[industry] = _checked_add(
            industry_values.get(industry, 0.0), value, "行业持仓市值"
        )
        position_values.append((code, value))
    total_market_value = 0.0
    for _, value in position_values:
        total_market_value = _checked_add(total_market_value, value, "组合持仓市值")
    sector_weights = {
        name: _checked_ratio(value, equity, "行业权重")
        for name, value in sorted(industry_values.items())
    }
    stock_weights = [
        _checked_ratio(value, equity, "个股权重")
        for _, value in position_values
    ]
    sorted_stock_weights = sorted(stock_weights, reverse=True)
    top_weights = {}
    for label, selected in (
        ("top5", sorted_stock_weights[:5]),
        ("top10", sorted_stock_weights[:10]),
    ):
        total = 0.0
        for weight in selected:
            total = _checked_add(total, weight, f"{label} 个股集中度")
        top_weights[label] = total
    sector_weight_values = list(sector_weights.values())
    industry_hhi = 0.0
    for weight in sector_weight_values:
        industry_hhi = _checked_add(
            industry_hhi, weight * weight, "行业集中度 HHI"
        )
    cash_weight = _checked_ratio(cash, equity, "现金权重")
    gross_exposure = _checked_ratio(total_market_value, equity, "总敞口")
    return {
        "trade_date": trade_date.isoformat(),
        "equity": equity,
        "cash": cash,
        "cash_weight": cash_weight,
        "gross_exposure": gross_exposure,
        "position_count": len(position_values),
        "top1_stock_weight": sorted_stock_weights[0] if sorted_stock_weights else 0.0,
        "top5_stock_weight": top_weights["top5"],
        "top10_stock_weight": top_weights["top10"],
        "industry_hhi": industry_hhi,
        "max_industry_weight": max(sector_weight_values, default=0.0),
        "industry_weights": sector_weights,
    }


def summarize_portfolio_risk(daily_snapshots):
    if not daily_snapshots:
        return {}

    if not isinstance(daily_snapshots, (list, tuple)):
        raise ValueError("daily_snapshots 必须是列表或元组")

    exposures = []
    industry_weights = []
    cash_weights = []
    for index, snapshot in enumerate(daily_snapshots):
        if not isinstance(snapshot, dict):
            raise ValueError(f"第 {index + 1} 个组合风险快照必须是字典")
        exposures.append(_finite_number(
            snapshot.get("gross_exposure"), f"第 {index + 1} 个快照总敞口", minimum=0.0
        ))
        industry_weights.append(_finite_number(
            snapshot.get("max_industry_weight"),
            f"第 {index + 1} 个快照最大行业权重", minimum=0.0
        ))
        cash_value = snapshot.get("cash_weight")
        if cash_value is not None:
            cash_weights.append(_finite_number(
                cash_value, f"第 {index + 1} 个快照现金权重", minimum=0.0
            ))

    try:
        average_cash_weight = (
            math.fsum(cash_weights) / len(cash_weights) if cash_weights else 0.0
        )
    except OverflowError as exc:
        raise ValueError("平均现金权重超出有限数值范围") from exc
    if not math.isfinite(average_cash_weight):
        raise ValueError("平均现金权重超出有限数值范围")
    return {
        "latest": daily_snapshots[-1],
        "peak_gross_exposure": max(exposures, default=0.0),
        "peak_industry_weight": max(industry_weights, default=0.0),
        "average_cash_weight": average_cash_weight,
        "method": "daily close market-value exposure; industry classification is point-in-time only when effective dates are supplied",
    }


def build_trade_attribution(trades, industry_lookup):
    grouped = {}
    for trade in trades:
        industry = industry_lookup(trade.get("code", ""), date.fromisoformat(trade["sell_date"]))
        item = grouped.setdefault(industry, {"industry": industry, "trade_count": 0, "realized_pnl": 0.0, "cost_basis": 0.0, "wins": 0, "losses": 0})
        pnl = trade.get("pnl")
        if pnl is None:
            continue
        pnl = _finite_number(pnl, "已实现盈亏")
        raw_cost_basis = trade.get("cost_basis")
        cost_basis = _finite_number(
            0.0 if raw_cost_basis is None else raw_cost_basis,
            "交易成本基础", minimum=0.0,
        )
        item["trade_count"] += 1
        item["realized_pnl"] = _checked_add(item["realized_pnl"], pnl, "行业已实现盈亏")
        item["cost_basis"] = _checked_add(item["cost_basis"], cost_basis, "行业交易成本基础")
        item["wins"] += int(pnl > 0)
        item["losses"] += int(pnl < 0)
    result = []
    for item in grouped.values():
        item["win_rate"] = item["wins"] / item["trade_count"] if item["trade_count"] else None
        item["realized_return_on_cost"] = (
            _checked_ratio(item["realized_pnl"], item["cost_basis"], "已实现成本收益率")
            if item["cost_basis"] > 0 else None
        )
        result.append(item)
    return sorted(result, key=lambda x: x["realized_pnl"], reverse=True)
