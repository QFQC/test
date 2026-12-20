from datetime import date

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ashare.database import (
    Base, DailyBar, DataQuality, Stock, TradeCalendar,
)
import ashare.backtest.data_loader as loader


@pytest.fixture
def mysql_loader_session(monkeypatch):
    # SQLite is used only as an isolated SQLAlchemy unit-test fixture. The
    # production loader itself issues portable ORM statements against MySQL.
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(loader, "SessionLocal", factory)
    with factory() as session:
        session.add_all([
            DailyBar(
                code="sh600000", trade_date=date(2024, 1, 2),
                open=10, high=10.5, low=9.8, close=10.2,
                volume=10000, amount=102000, source="baostock",
                adjust_type="qfq",
            ),
            DailyBar(
                code="sh600000", trade_date=date(2024, 1, 2),
                open=10, high=10.5, low=9.8, close=10.2,
                volume=10000, amount=102000, source="baostock",
                adjust_type="none", pe_ttm=10.0, pb_mrq=1.2,
                is_st=0, preclose=10.0, tradestatus=1,
            ),
            DataQuality(
                code="sh600000", trade_date=date(2024, 1, 2),
                source="baostock", adjust_type="qfq",
                quality_status="passed",
            ),
            DataQuality(
                code="sh600000", trade_date=date(2024, 1, 2),
                source="baostock", adjust_type="none",
                quality_status="passed",
            ),
            Stock(
                code="sh600000", name="浦发银行", market="sh",
                listing_status="listed", listing_date=date(1999, 11, 10),
            ),
            TradeCalendar(
                market="cn", trade_date=date(2024, 1, 2), is_open=1,
                source="test",
            ),
        ])
        session.commit()
    yield factory
    engine.dispose()


def test_mysql_orm_loader_reads_approved_bars_and_raw_valuation(mysql_loader_session):
    frame = loader.load_backtest_data(
        date(2024, 1, 1), date(2024, 1, 31),
        ["sh600000"], source="baostock", adjust_type="qfq",
    )
    assert len(frame) == 1
    assert frame.iloc[0]["close"] == pytest.approx(10.2)
    assert frame.iloc[0]["pe_ttm"] == pytest.approx(10.0)
    assert frame.iloc[0]["is_st"] == 0
    assert frame.iloc[0]["preclose"] == pytest.approx(10.0)


def test_mysql_orm_loader_rejects_rows_with_failed_quality(mysql_loader_session):
    with mysql_loader_session() as session:
        session.add(DataQuality(
            code="sh600000", trade_date=date(2024, 1, 2),
            source="baostock", adjust_type="qfq",
            quality_status="failed",
        ))
        session.commit()
    with pytest.raises(ValueError, match="没有行情数据"):
        loader.load_backtest_data(
            date(2024, 1, 1), date(2024, 1, 31),
            ["sh600000"], source="baostock", adjust_type="qfq",
        )


def test_mysql_orm_loader_reads_stock_metadata_and_calendar(mysql_loader_session):
    metadata = loader.load_stock_metadata(["sh600000"])
    assert metadata["sh600000"]["name"] == "浦发银行"
    assert loader.load_calendar(
        date(2024, 1, 1), date(2024, 1, 31)
    ) == [date(2024, 1, 2)]


def test_backtest_snapshot_reuses_one_database_session(mysql_loader_session):
    with loader.backtest_read_snapshot():
        active = loader._ACTIVE_READ_SESSION.get()
        assert active is not None
        frame = loader.load_backtest_data(
            date(2024, 1, 1), date(2024, 1, 31),
            ["sh600000"], source="baostock", adjust_type="qfq",
        )
        assert not frame.empty
        assert loader._ACTIVE_READ_SESSION.get() is active
    assert loader._ACTIVE_READ_SESSION.get() is None

def test_production_database_guard_rejects_sqlite(monkeypatch):
    from ashare.database import create_database_engine

    monkeypatch.setenv("STOCK1_REQUIRE_MYSQL", "true")
    with pytest.raises(RuntimeError, match="生产运行要求 MySQL"):
        create_database_engine("sqlite+pysqlite:///:memory:")
