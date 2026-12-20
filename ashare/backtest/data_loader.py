from datetime import date
from pathlib import Path
import math
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
import pandas as pd


_ACTIVE_READ_SNAPSHOT = ContextVar("backtest_read_snapshot", default=None)


def _database_path():
    # Use the same config-file precedence as the application, without importing
    # ashare.database (whose import initializes the ORM schema).
    from ashare.config import load_config

    project_root = Path(__file__).resolve().parents[2]
    config = load_config()
    raw_path = (config.get("database") or {}).get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("系统配置缺少有效 database.path")
    path = Path(raw_path).expanduser()
    return path.resolve() if path.is_absolute() else (project_root / path).resolve()


def _readonly_connection():
    active = _ACTIVE_READ_SNAPSHOT.get()
    if active is not None:
        return active
    path = _database_path()
    if not path.exists():
        raise FileNotFoundError(f"数据库文件不存在：{path}")
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def backtest_read_snapshot():
    """Pin every SQLite-backed backtest input to one read transaction."""
    if _ACTIVE_READ_SNAPSHOT.get() is not None:
        raise RuntimeError("不允许嵌套创建回测数据库快照")
    conn = _readonly_connection()
    token = None
    try:
        conn.execute("BEGIN")
        # A read transaction is deferred in SQLite; this first read establishes
        # the WAL snapshot before any loader can observe mutable tables.
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        token = _ACTIVE_READ_SNAPSHOT.set(conn)
        yield conn
    finally:
        if token is not None:
            _ACTIVE_READ_SNAPSHOT.reset(token)
        _close_connection(conn)


def _close_connection(conn):
    if conn is not _ACTIVE_READ_SNAPSHOT.get():
        conn.close()


def _table_columns(conn, table):
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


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


def load_backtest_data(start_date, end_date, codes=None,
                       source="baostock", adjust_type="qfq", session=None,
                       include_fundamentals=False):
    """SQLite mode=ro 只读加载；可选读取数据库已有的涨跌停价列。"""
    codes = _validate_codes(codes)
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source 必须是非空字符串")
    if adjust_type not in ("none", "qfq", "hfq"):
        raise ValueError("adjust_type 仅支持 none/qfq/hfq")
    conn = _readonly_connection()
    try:
        columns = _table_columns(conn, "daily_bars")
        required = {"code", "trade_date", "open", "high", "low", "close",
                    "volume", "amount", "source", "adjust_type"}
        missing = required - columns
        if missing:
            raise ValueError(f"daily_bars 缺少必要字段：{sorted(missing)}")
        optional = [
            x for x in (
                "preclose", "turn", "tradestatus", "pct_chg",
                "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st",
                "upper_limit", "lower_limit",
            )
            if x in columns
        ]
        selected = [
            "b.code AS code", "b.trade_date AS trade_date",
            "b.open AS open", "b.high AS high", "b.low AS low",
            "b.close AS close", "b.volume AS volume", "b.amount AS amount",
            "b.source AS source", "b.adjust_type AS adjust_type",
        ]
        valuation_fields = {
            "preclose", "turn", "tradestatus", "pct_chg",
            "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st",
        }
        join_valuation = (
            adjust_type != "none"
            and {"pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st"}.issubset(columns)
        )
        for column in optional:
            if join_valuation and column in valuation_fields:
                selected.append(
                    f"COALESCE(b.{column}, v.{column}) AS {column}"
                )
            else:
                selected.append(f"b.{column} AS {column}")
        valuation_join = (
            "LEFT JOIN daily_bars v "
            "ON v.code = b.code AND v.trade_date = b.trade_date "
            "AND v.source = b.source AND v.adjust_type = 'none' "
            "AND EXISTS (SELECT 1 FROM data_quality vq "
            "WHERE vq.code = v.code AND vq.trade_date = v.trade_date "
            "AND vq.source = v.source AND vq.adjust_type = v.adjust_type "
            "AND vq.quality_status = 'passed') "
            "AND NOT EXISTS (SELECT 1 FROM data_quality vq_bad "
            "WHERE vq_bad.code = v.code AND vq_bad.trade_date = v.trade_date "
            "AND vq_bad.source = v.source AND vq_bad.adjust_type = v.adjust_type "
            "AND vq_bad.quality_status != 'passed') "
            if join_valuation else ""
        )
        sql = (
            f"SELECT {','.join(selected)} FROM daily_bars b "
            f"{valuation_join}"
            "WHERE b.trade_date >= ? AND b.trade_date <= ? "
            "AND b.source = ? AND b.adjust_type = ? "
            "AND EXISTS (SELECT 1 FROM data_quality q "
            "WHERE q.code = b.code AND q.trade_date = b.trade_date "
            "AND q.source = b.source AND q.adjust_type = b.adjust_type "
            "AND q.quality_status = 'passed') "
            "AND NOT EXISTS (SELECT 1 FROM data_quality q_bad "
            "WHERE q_bad.code = b.code AND q_bad.trade_date = b.trade_date "
            "AND q_bad.source = b.source AND q_bad.adjust_type = b.adjust_type "
            "AND q_bad.quality_status != 'passed')"
        )
        params = [start_date.isoformat(), end_date.isoformat(), source, adjust_type]
        if codes:
            sql += " AND b.code IN (" + ",".join("?" for _ in codes) + ")"
            params.extend(codes)
        sql += " ORDER BY b.trade_date, b.code"
        frame = pd.DataFrame([dict(r) for r in conn.execute(sql, params).fetchall()])
        if frame.empty:
            raise ValueError(
                f"没有行情数据：{start_date} 至 {end_date}, "
                f"source={source}, adjust_type={adjust_type}"
            )
        frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
        for col in ("open", "high", "low", "close", "volume", "amount", *optional):
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
        for col in optional:
            values = frame[col].dropna()
            if not values.map(lambda value: math.isfinite(float(value))).all():
                raise ValueError(f"行情可选字段 {col} 包含无穷值")
        for col in ("tradestatus", "is_st"):
            if col in frame.columns:
                values = frame[col].dropna()
                if not values.isin([0, 1]).all():
                    raise ValueError(f"行情字段 {col} 仅允许 0 或 1")
        for col in ("preclose", "turn"):
            if col in frame.columns and (frame[col].dropna() < 0).any():
                raise ValueError(f"行情字段 {col} 不能为负数")
        if include_fundamentals and codes is not None:
            snapshot_table = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='financial_statement_snapshots'"
            ).fetchone()
            if snapshot_table is not None:
                snapshot_rows = conn.execute(
                    "SELECT code, ann_date, report_period, roe, debt_to_assets, "
                    "revenue_growth, profit_growth, gross_margin, current_ratio, "
                    "quick_ratio, operating_cashflow_to_revenue, eps, bps "
                    "FROM financial_statement_snapshots "
                    "WHERE source = ? AND ann_date <= ? AND code IN ("
                    + ",".join("?" for _ in codes)
                    + ") ORDER BY ann_date, code, report_period",
                    ["baostock_financial", end_date.isoformat(), *codes],
                ).fetchall()
                if snapshot_rows:
                    from ashare.ml.point_in_time import attach_point_in_time_fundamentals
                    snapshots = pd.DataFrame([dict(row) for row in snapshot_rows])
                    frame = attach_point_in_time_fundamentals(frame, snapshots)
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
        return frame.sort_values(["trade_date", "code"]).reset_index(drop=True)
    finally:
        _close_connection(conn)


def load_stock_metadata(codes, session=None):
    codes = _validate_codes(codes)
    if codes is None:
        raise ValueError("load_stock_metadata 必须提供明确的 codes")
    conn = _readonly_connection()
    try:
        columns = _table_columns(conn, "stocks")
        wanted = ["code", "name", "market", "board", "listing_date",
                  "delisting_date", "listing_status"]
        selected = [x for x in wanted if x in columns]
        if "code" not in selected:
            raise ValueError("stocks 表缺少 code 字段")
        rows = conn.execute(
            f"SELECT {','.join(selected)} FROM stocks WHERE code IN ("
            + ",".join("?" for _ in codes) + ")",
            list(codes),
        ).fetchall()
        result = {}
        for row in rows:
            item = dict(row)
            # Current stock name is not a point-in-time ST history source.
            item["is_st"] = None
            result[item["code"]] = item
        return result
    finally:
        _close_connection(conn)


def load_calendar(start_date, end_date, market="cn"):
    conn = _readonly_connection()
    try:
        columns = _table_columns(conn, "trade_calendar")
        if not {"trade_date", "market", "is_open"}.issubset(columns):
            raise ValueError("trade_calendar 表缺少必要字段")
        rows = conn.execute(
            """
            SELECT trade_date FROM trade_calendar
            WHERE lower(market) = lower(?) AND is_open = 1
              AND trade_date >= ? AND trade_date <= ?
            ORDER BY trade_date
            """,
            (market, start_date.isoformat(), end_date.isoformat()),
        ).fetchall()
        days = [date.fromisoformat(row["trade_date"][:10]) for row in rows]
        if not days:
            raise ValueError("指定区间没有交易日历数据，拒绝按自然日猜测交易日")
        return days
    finally:
        _close_connection(conn)
