"""Runtime guarantees for SQLite connections used by the application."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ashare.database import engine


def test_sqlite_connections_enable_foreign_keys_and_busy_timeout():
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() >= 30000


def test_sqlite_rejects_stock_pool_items_with_unknown_stock_codes():
    with engine.begin() as connection:
        pool_id = connection.execute(
            text("INSERT INTO stock_pools(name) VALUES ('fk-check-pool') RETURNING id")
        ).scalar_one()

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO stock_pool_items(pool_id, code) "
                    "VALUES (:pool_id, 'missing-stock-code')"
                ),
                {"pool_id": pool_id},
            )

    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM stock_pools WHERE id = :pool_id"),
            {"pool_id": pool_id},
        )
