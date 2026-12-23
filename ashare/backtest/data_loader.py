"""MySQL/SQLAlchemy-backed, point-in-time historical data access for backtests.

All backtest inputs are read from the configured application database. A single
SQLAlchemy transaction is pinned for each run so market bars, quality records,
metadata and financial snapshots share one consistent database snapshot.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
import math

import pandas as pd
from sqlalchemy import and_, select

from ashare.database import (
    DailyBar,
    DataQuality,
    FinancialStatementSnapshot,
    SessionLocal,
    Stock,
    TradeCalendar,
)

_ACTIVE_READ_SESSION = ContextVar("backtest_read_session", default=None)


def _validate_codes(codes):
    if codes is None:
        return None
    if isinstance(codes, str):
        codes = [codes]
    if not isinstance(codes, (list, tuple)) or not codes:
        raise ValueError("codes 必须是非空字符串列表，或 None（表示全市场）")
    normalized = [str(code).strip() for code in codes]
    if any(not code for code in normalized):
        raise ValueError("codes 不得包含空代码")
    if len(normalized) != len(set(normalized)):
        raise ValueError("codes 不得包含重复代码")
    return normalized


@contextmanager
def _session_scope(session=None):
    active = session or _ACTIVE_READ_SESSION.get()
    if active is not None:
        yield active
        return
    with SessionLocal() as owned:
        yield owned


@contextmanager
def backtest_read_snapshot():
    """Pin all backtest reads to one repeatable-read-capable SQL transaction."""
    if _ACTIVE_READ_SESSION.get() is not None:
        raise RuntimeError("不允许嵌套创建回测数据库快照")
    session = SessionLocal()
    token = None
    try:
        # Pin MySQL to REPEATABLE READ explicitly so every subsequent query
        # observes the same committed database snapshot, even if server defaults
        # have been customized by the operator.
        if session.get_bind().dialect.name == "mysql":
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        session.execute(select(TradeCalendar.id).limit(1)).first()
        token = _ACTIVE_READ_SESSION.set(session)
        yield session
    finally:
        if token is not None:
            _ACTIVE_READ_SESSION.reset(token)
        session.close()


def _quality_approved(session, rows, *, source, adjust_type,
                      require_complete=False):
    if not rows:
        return []
    keys = {(row.code, row.trade_date) for row in rows}
    codes = sorted({code for code, _ in keys})
    dates = [day for _, day in keys]
    quality_rows = session.scalars(
        select(DataQuality).where(
            DataQuality.code.in_(codes),
            DataQuality.trade_date >= min(dates),
            DataQuality.trade_date <= max(dates),
            DataQuality.source == source,
            DataQuality.adjust_type == adjust_type,
        )
    ).all()
    statuses = {}
    for item in quality_rows:
        statuses.setdefault((item.code, item.trade_date), set()).add(item.quality_status)
    approved = [
        row for row in rows
        if statuses.get((row.code, row.trade_date), set()) == {"passed"}
    ]
    if require_complete and len(approved) != len(rows):
        rejected = len(rows) - len(approved)
        raise ValueError(
            f"模型晋级所需行情质量覆盖不完整：{rejected}/{len(rows)} 条行情缺少唯一 passed 质量记录"
        )
    return approved


def _rows_frame(rows):
    return pd.DataFrame([
        {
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
        for row in rows
    ])


def load_backtest_data(start_date, end_date, codes=None,
                       source="baostock", adjust_type="qfq", session=None,
                       include_fundamentals=False,
                       require_complete_quality=False):
    """Load quality-approved daily bars from the configured MySQL database."""
    codes = _validate_codes(codes)
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source 必须是非空字符串")
    if adjust_type not in ("none", "qfq", "hfq"):
        raise ValueError("adjust_type 仅支持 none/qfq/hfq")
    if type(start_date) is not date or type(end_date) is not date or start_date > end_date:
        raise ValueError("回测日期范围无效")

    quality_evidence = {
        "status": "passed", "require_complete": bool(require_complete_quality),
        "primary": None,
        "raw_valuation": {"status": "not_required"} if adjust_type == "none" else None,
    }
    pit_evidence = {"status": "not_required", "source": None, "rows": 0, "covered_rows": 0}
    with _session_scope(session) as db:
        statement = select(DailyBar).where(
            DailyBar.trade_date >= start_date,
            DailyBar.trade_date <= end_date,
            DailyBar.source == source,
            DailyBar.adjust_type == adjust_type,
        )
        if codes is not None:
            statement = statement.where(DailyBar.code.in_(codes))
        bars = db.scalars(statement.order_by(DailyBar.trade_date, DailyBar.code)).all()
        primary_rows = len(bars)
        bars = _quality_approved(
            db, bars, source=source, adjust_type=adjust_type,
            require_complete=require_complete_quality,
        )
        quality_evidence["primary"] = {
            "source": source, "adjust_type": adjust_type,
            "rows": primary_rows, "passed_rows": len(bars),
            "coverage": (len(bars) / primary_rows) if primary_rows else 0.0,
            "status": "passed" if primary_rows and len(bars) == primary_rows else "incomplete",
        }
        if not bars:
            raise ValueError(
                f"没有行情数据：{start_date} 至 {end_date}, "
                f"source={source}, adjust_type={adjust_type}"
            )
        frame = _rows_frame(bars)

        # Valuation and ST fields are sourced from unadjusted bars only after
        # their matching raw row has passed data-quality checks.
        if adjust_type != "none":
            raw_statement = select(DailyBar).where(
                DailyBar.trade_date >= start_date,
                DailyBar.trade_date <= end_date,
                DailyBar.source == source,
                DailyBar.adjust_type == "none",
            )
            if codes is not None:
                raw_statement = raw_statement.where(DailyBar.code.in_(codes))
            raw_rows = db.scalars(raw_statement).all()
            raw_row_count = len(raw_rows)
            adjusted_keys = {(row.code, row.trade_date) for row in bars}
            raw_keys = {(row.code, row.trade_date) for row in raw_rows}
            missing_raw = adjusted_keys - raw_keys
            if require_complete_quality and missing_raw:
                raise ValueError(
                    f"复权行情对应原始估值行情覆盖不完整：缺少 {len(missing_raw)} 条"
                )
            raw_rows = _quality_approved(
                db, raw_rows, source=source, adjust_type="none",
                require_complete=require_complete_quality,
            )
            quality_evidence["raw_valuation"] = {
                "source": source, "adjust_type": "none",
                "rows": raw_row_count, "passed_rows": len(raw_rows),
                "coverage": (len(raw_rows) / raw_row_count) if raw_row_count else 0.0,
                "missing_matching_rows": len(missing_raw),
                "status": "passed" if raw_row_count and not missing_raw and len(raw_rows) == raw_row_count else "incomplete",
            }
            valuation = {
                (row.code, row.trade_date): row for row in raw_rows
            }
            for column in ("preclose", "turn", "tradestatus", "pct_chg",
                           "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st"):
                raw_values = [
                    getattr(valuation.get((row.code, row.trade_date)), column, None)
                    for row in bars
                ]
                if column in frame:
                    frame[column] = frame[column].where(frame[column].notna(), raw_values)
                else:
                    frame[column] = raw_values

        if include_fundamentals and codes is not None:
            snapshots = db.scalars(
                select(FinancialStatementSnapshot).where(
                    FinancialStatementSnapshot.code.in_(codes),
                    FinancialStatementSnapshot.source == "baostock_financial",
                    FinancialStatementSnapshot.ann_date <= end_date,
                ).order_by(
                    FinancialStatementSnapshot.ann_date,
                    FinancialStatementSnapshot.code,
                    FinancialStatementSnapshot.report_period,
                )
            ).all()
            snapshot_count = len(snapshots)
            if snapshots:
                snapshot_frame = pd.DataFrame([{
                    "code": row.code,
                    "ann_date": row.ann_date,
                    "report_period": row.report_period,
                    "roe": row.roe,
                    "debt_to_assets": row.debt_to_assets,
                    "revenue_growth": row.revenue_growth,
                    "profit_growth": row.profit_growth,
                    "gross_margin": row.gross_margin,
                    "current_ratio": row.current_ratio,
                    "quick_ratio": row.quick_ratio,
                    "operating_cashflow_to_revenue": row.operating_cashflow_to_revenue,
                    "eps": row.eps,
                    "bps": row.bps,
                } for row in snapshots])
                from ashare.ml.point_in_time import attach_point_in_time_fundamentals
                frame = attach_point_in_time_fundamentals(frame, snapshot_frame)
            else:
                from ashare.ml.point_in_time import PIT_SNAPSHOT_MARKER
                frame[PIT_SNAPSHOT_MARKER] = False
            from ashare.ml.point_in_time import PIT_SNAPSHOT_MARKER
            covered_rows = int(frame[PIT_SNAPSHOT_MARKER].fillna(False).eq(True).sum())
            pit_evidence = {
                "status": "available" if len(frame) and covered_rows == len(frame) else "partial" if covered_rows else "missing",
                "source": "baostock_financial",
                "snapshot_count": snapshot_count,
                "rows": len(frame),
                "covered_rows": covered_rows,
                "announcement_date_policy": "ann_date < signal_date",
                "report_period_policy": "report_period <= signal_date",
            }

    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    for col in ("open", "high", "low", "close", "volume", "amount",
                "preclose", "turn", "tradestatus", "pct_chg", "pe_ttm",
                "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st"):
        if col in frame:
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    optional = [c for c in ("preclose", "turn", "tradestatus", "pct_chg",
                            "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st")
                if c in frame]
    for col in optional:
        values = frame[col].dropna()
        if not values.map(lambda value: math.isfinite(float(value))).all():
            raise ValueError(f"行情可选字段 {col} 包含无穷值")
    for col in ("tradestatus", "is_st"):
        if col in frame and not frame[col].dropna().isin([0, 1]).all():
            raise ValueError(f"行情字段 {col} 仅允许 0 或 1")
    for col in ("preclose", "turn"):
        if col in frame and (frame[col].dropna() < 0).any():
            raise ValueError(f"行情字段 {col} 不能为负数")
    if frame["trade_date"].isna().any():
        raise ValueError("行情存在无效交易日期")
    if frame.duplicated(["code", "trade_date", "source", "adjust_type"]).any():
        raise ValueError("行情存在重复键，拒绝回测")
    numeric = frame[["open", "high", "low", "close", "volume", "amount"]]
    if not numeric.map(lambda x: pd.notna(x) and float("-inf") < float(x) < float("inf")).all().all():
        raise ValueError("行情存在空值或非有限数值")
    if (frame[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("行情价格必须大于 0")
    if (frame[["volume", "amount"]] < 0).any().any():
        raise ValueError("成交量和成交额不能为负")
    invalid = (
        (frame["high"] < frame[["open", "close", "low"]].max(axis=1))
        | (frame["low"] > frame[["open", "close", "high"]].min(axis=1))
    )
    if invalid.any():
        raise ValueError("行情存在不符合 OHLC 关系的记录")
    result = frame.sort_values(["trade_date", "code"]).reset_index(drop=True)
    quality_evidence["status"] = (
        "passed" if quality_evidence["primary"]["status"] == "passed"
        and quality_evidence["raw_valuation"]["status"] in {"passed", "not_required"}
        else "incomplete"
    )
    result.attrs["data_quality_evidence"] = quality_evidence
    result.attrs["point_in_time_fundamentals_evidence"] = pit_evidence
    return result


def load_stock_metadata(codes, session=None):
    codes = _validate_codes(codes)
    if codes is None:
        raise ValueError("load_stock_metadata 必须提供明确的 codes")
    with _session_scope(session) as db:
        rows = db.scalars(select(Stock).where(Stock.code.in_(codes))).all()
        result = {}
        for row in rows:
            result[row.code] = {
                "code": row.code,
                "name": row.name,
                "market": row.market,
                "board": row.board,
                "listing_date": row.listing_date,
                "delisting_date": row.delisting_date,
                "listing_status": row.listing_status,
                # Current stock name is not a point-in-time ST history source.
                "is_st": None,
            }
        return result


def load_calendar(start_date, end_date, market="cn", session=None):
    with _session_scope(session) as db:
        rows = db.scalars(
            select(TradeCalendar.trade_date).where(
                TradeCalendar.market.ilike(market),
                TradeCalendar.is_open == 1,
                TradeCalendar.trade_date >= start_date,
                TradeCalendar.trade_date <= end_date,
            ).order_by(TradeCalendar.trade_date)
        ).all()
        days = list(rows)
    if not days:
        raise ValueError("指定区间没有交易日历数据，拒绝按自然日猜测交易日")
    return days
