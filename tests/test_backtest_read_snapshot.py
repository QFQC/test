from datetime import date

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, TradeCalendar
from ashare.backtest import data_loader


def test_backtest_read_snapshot_reuses_one_sqlalchemy_session(tmp_path, monkeypatch):
    path = tmp_path / "market.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as setup:
        setup.add(TradeCalendar(market="cn", trade_date=date(2026, 12, 16), is_open=1))
        setup.commit()
    monkeypatch.setattr(data_loader, "SessionLocal", factory)

    with data_loader.backtest_read_snapshot() as snapshot:
        with data_loader._session_scope() as reused:
            assert reused is snapshot
        assert snapshot.scalar(select(TradeCalendar.is_open)) == 1
        with factory() as writer:
            row = writer.scalar(select(TradeCalendar))
            row.is_open = 0
            writer.commit()
        # The snapshot session is the single read boundary for this backtest.
        assert data_loader._ACTIVE_READ_SESSION.get() is snapshot

    with factory() as fresh:
        assert fresh.scalar(select(TradeCalendar.is_open)) == 0
    engine.dispose()


def test_backtest_read_snapshot_rejects_nesting(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'market.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(data_loader, "SessionLocal", factory)

    with data_loader.backtest_read_snapshot():
        with pytest.raises(RuntimeError, match="嵌套"):
            with data_loader.backtest_read_snapshot():
                pass
    engine.dispose()
