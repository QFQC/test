"""Create persistent paper-trading account, order, fill, ledger and position tables."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ashare.data.legacy_sqlite_migration_guard import backup_database, verify_database


DDL = (
    """CREATE TABLE IF NOT EXISTS paper_accounts (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 100),
        currency TEXT NOT NULL DEFAULT 'CNY' CHECK(currency = 'CNY'),
        initial_cash NUMERIC NOT NULL CHECK(initial_cash > 0),
        cash_balance NUMERIC NOT NULL CHECK(cash_balance >= 0),
        reserved_cash NUMERIC NOT NULL DEFAULT 0 CHECK(reserved_cash >= 0),
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'disabled')),
        version INTEGER NOT NULL DEFAULT 1 CHECK(version > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK(cash_balance >= reserved_cash)
    )""",
    """CREATE TABLE IF NOT EXISTS paper_orders (
        id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES paper_accounts(id) ON DELETE RESTRICT,
        client_order_id TEXT NOT NULL CHECK(length(trim(client_order_id)) BETWEEN 1 AND 128),
        code TEXT NOT NULL CHECK(length(trim(code)) BETWEEN 1 AND 10),
        side TEXT NOT NULL CHECK(side IN ('buy', 'sell')),
        order_type TEXT NOT NULL CHECK(order_type IN ('limit', 'market')),
        quantity INTEGER NOT NULL CHECK(quantity > 0),
        limit_price NUMERIC,
        status TEXT NOT NULL CHECK(status IN ('pending', 'partially_filled', 'filled', 'cancelled', 'rejected', 'expired')),
        filled_quantity INTEGER NOT NULL DEFAULT 0 CHECK(filled_quantity >= 0 AND filled_quantity <= quantity),
        average_fill_price NUMERIC NOT NULL DEFAULT 0 CHECK(average_fill_price >= 0),
        cumulative_fees NUMERIC NOT NULL DEFAULT 0 CHECK(cumulative_fees >= 0),
        reserved_amount NUMERIC NOT NULL DEFAULT 0 CHECK(reserved_amount >= 0),
        reason TEXT NOT NULL DEFAULT '',
        reject_reason TEXT,
        market_snapshot_id TEXT,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(account_id, client_order_id),
        CHECK((order_type = 'limit' AND limit_price > 0) OR (order_type = 'market' AND limit_price IS NULL))
    )""",
    """CREATE TABLE IF NOT EXISTS paper_fills (
        id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES paper_accounts(id) ON DELETE RESTRICT,
        order_id TEXT NOT NULL REFERENCES paper_orders(id) ON DELETE RESTRICT,
        idempotency_key TEXT NOT NULL UNIQUE,
        code TEXT NOT NULL,
        side TEXT NOT NULL CHECK(side IN ('buy', 'sell')),
        trade_date TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK(quantity > 0),
        price NUMERIC NOT NULL CHECK(price > 0),
        gross_amount NUMERIC NOT NULL CHECK(gross_amount > 0),
        commission NUMERIC NOT NULL CHECK(commission >= 0),
        stamp_duty NUMERIC NOT NULL CHECK(stamp_duty >= 0),
        transfer_fee NUMERIC NOT NULL CHECK(transfer_fee >= 0),
        slippage NUMERIC NOT NULL CHECK(slippage >= 0),
        net_cash_change NUMERIC NOT NULL,
        market_snapshot_id TEXT,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS paper_ledger_entries (
        id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES paper_accounts(id) ON DELETE RESTRICT,
        idempotency_key TEXT NOT NULL UNIQUE,
        event_type TEXT NOT NULL CHECK(event_type IN ('deposit', 'withdrawal', 'buy_fill', 'sell_fill', 'buy_reservation', 'reservation_release', 'fee_adjustment', 'corporate_action')),
        reference_id TEXT,
        amount NUMERIC NOT NULL CHECK(amount != 0),
        balance_after NUMERIC NOT NULL CHECK(balance_after >= 0),
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS paper_positions (
        account_id TEXT NOT NULL REFERENCES paper_accounts(id) ON DELETE RESTRICT,
        code TEXT NOT NULL,
        quantity INTEGER NOT NULL DEFAULT 0 CHECK(quantity >= 0),
        sellable_quantity INTEGER NOT NULL DEFAULT 0 CHECK(sellable_quantity >= 0 AND sellable_quantity <= quantity),
        average_cost NUMERIC NOT NULL DEFAULT 0 CHECK(average_cost >= 0),
        version INTEGER NOT NULL DEFAULT 1 CHECK(version > 0),
        updated_at TEXT NOT NULL,
        PRIMARY KEY(account_id, code)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_paper_orders_account_created ON paper_orders(account_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_paper_orders_account_status ON paper_orders(account_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_paper_fills_account_date ON paper_fills(account_id, trade_date)",
    "CREATE INDEX IF NOT EXISTS idx_paper_fills_order ON paper_fills(order_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_paper_ledger_account_created ON paper_ledger_entries(account_id, created_at)",
)


def upgrade(database: Path) -> Path:
    database = Path(database).expanduser()
    if database.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    database = database.resolve()
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{database}")
    backup_path = backup_database(database)
    connection = sqlite3.connect(str(database), timeout=30)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in DDL:
                connection.execute(statement)
            required = {
                "paper_accounts", "paper_orders", "paper_fills",
                "paper_ledger_entries", "paper_positions",
            }
            existing = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            missing = sorted(required - existing)
            if missing:
                raise RuntimeError(f"模拟交易表创建验证失败：{missing}")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    finally:
        connection.close()
    verify_database(database)
    return backup_path
