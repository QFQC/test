import sqlite3
from datetime import date

import pandas as pd
import pytest

from ashare.backtest import data_loader


def _connection():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE daily_bars (
            code TEXT NOT NULL, trade_date TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL,
            volume REAL, amount REAL, source TEXT, adjust_type TEXT,
            pe_ttm REAL, pb_mrq REAL, ps_ttm REAL, pcf_ncf_ttm REAL,
            is_st INTEGER
        );
        CREATE TABLE data_quality (
            id INTEGER PRIMARY KEY, code TEXT NOT NULL,
            trade_date TEXT NOT NULL, source TEXT NOT NULL,
            adjust_type TEXT NOT NULL, quality_status TEXT NOT NULL
        );
    """)
    return conn


def _bar(conn, code, adjust_type="qfq", close=10.0):
    conn.execute(
        "INSERT INTO daily_bars VALUES (?, '2026-12-16', ?, ?, ?, ?, 1000, 10000, 'baostock', ?, 8, 1, 2, 3, 0)",
        (code, close, close + 1, close - 1, close, adjust_type),
    )


def _quality(conn, code, status, adjust_type="qfq"):
    conn.execute(
        "INSERT INTO data_quality (code, trade_date, source, adjust_type, quality_status) "
        "VALUES (?, '2026-12-16', 'baostock', ?, ?)",
        (code, adjust_type, status),
    )


def test_backtest_loader_requires_explicit_passed_quality(monkeypatch):
    conn = _connection()
    _bar(conn, "sh600000")
    _bar(conn, "sh600001")
    _bar(conn, "sh600002")
    _quality(conn, "sh600000", "passed")
    _quality(conn, "sh600001", "pending")
    # sh600002 intentionally has no quality audit.
    conn.commit()
    monkeypatch.setattr(data_loader, "_readonly_connection", lambda: conn)

    frame = data_loader.load_backtest_data(
        date(2026, 12, 16), date(2026, 12, 16),
        source="baostock", adjust_type="qfq",
    )
    assert frame["code"].tolist() == ["sh600000"]
    conn.close()


def test_backtest_loader_rejects_mixed_passed_and_pending_quality(monkeypatch):
    conn = _connection()
    _bar(conn, "sh600000")
    _quality(conn, "sh600000", "passed")
    _quality(conn, "sh600000", "pending")
    conn.commit()
    monkeypatch.setattr(data_loader, "_readonly_connection", lambda: conn)

    with pytest.raises(ValueError, match="没有行情数据"):
        data_loader.load_backtest_data(
            date(2026, 12, 16), date(2026, 12, 16),
            source="baostock", adjust_type="qfq",
        )
    conn.close()


def test_backtest_loader_excludes_unverified_valuation_snapshot(monkeypatch):
    conn = _connection()
    _bar(conn, "sh600000", "qfq", 12.0)
    _bar(conn, "sh600000", "none", 10.0)
    conn.execute(
        "UPDATE daily_bars SET pe_ttm=NULL, pb_mrq=NULL, ps_ttm=NULL, "
        "pcf_ncf_ttm=NULL, is_st=NULL WHERE adjust_type='qfq'"
    )
    _quality(conn, "sh600000", "passed", "qfq")
    _quality(conn, "sh600000", "pending", "none")
    conn.commit()
    monkeypatch.setattr(data_loader, "_readonly_connection", lambda: conn)

    frame = data_loader.load_backtest_data(
        date(2026, 12, 16), date(2026, 12, 16),
        source="baostock", adjust_type="qfq",
    )
    assert len(frame) == 1
    assert frame.loc[0, "close"] == 12.0
    assert pd.isna(frame.loc[0, "pe_ttm"])
    conn.close()
