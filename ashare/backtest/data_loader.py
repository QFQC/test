from datetime import date
from pathlib import Path
import sqlite3
import pandas as pd


def _database_path():
    project_root = Path(__file__).resolve().parents[2]
    config_path = project_root / "config" / "config.yaml"
    if not config_path.exists():
        raise FileNotFoundError(f"找不到配置文件：{config_path}")
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取 config.yaml 需要 PyYAML") from exc
    with config_path.open("r", encoding="utf-8-sig") as f:
        config = yaml.safe_load(f) or {}
    raw_path = (config.get("database") or {}).get("path")
    if not raw_path:
        raise ValueError("config/config.yaml 缺少 database.path")
    path = Path(raw_path)
    return path if path.is_absolute() else (project_root / path).resolve()


def _readonly_connection():
    path = _database_path()
    if not path.exists():
        raise FileNotFoundError(f"数据库文件不存在：{path}")
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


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
                       source="baostock", adjust_type="qfq", session=None):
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
        optional = [x for x in ("upper_limit", "lower_limit") if x in columns]
        selected = [
            "code", "trade_date", "open", "high", "low", "close",
            "volume", "amount", "source", "adjust_type",
        ] + optional
        sql = (
            f"SELECT {','.join(selected)} FROM daily_bars "
            "WHERE trade_date >= ? AND trade_date <= ? "
            "AND source = ? AND adjust_type = ?"
        )
        params = [start_date.isoformat(), end_date.isoformat(), source, adjust_type]
        if codes:
            sql += " AND code IN (" + ",".join("?" for _ in codes) + ")"
            params.extend(codes)
        sql += " ORDER BY trade_date, code"
        frame = pd.DataFrame([dict(r) for r in conn.execute(sql, params).fetchall()])
        if frame.empty:
            raise ValueError(
                f"没有行情数据：{start_date} 至 {end_date}, "
                f"source={source}, adjust_type={adjust_type}"
            )
        frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
        for col in ("open", "high", "low", "close", "volume", "amount", *optional):
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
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
        conn.close()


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
        conn.close()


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
        conn.close()
