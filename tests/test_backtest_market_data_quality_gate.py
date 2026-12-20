from datetime import date

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ashare.database import Base, DailyBar, DataQuality
from ashare.backtest import data_loader


@pytest.fixture
def market_session(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(data_loader, "SessionLocal", factory)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _bar(session, code, adjust_type="qfq", close=10.0):
    session.add(DailyBar(
        code=code, trade_date=date(2026, 12, 16),
        open=close, high=close + 1, low=close - 1, close=close,
        volume=1000, amount=10000, source="baostock",
        adjust_type=adjust_type, pe_ttm=8, pb_mrq=1,
        ps_ttm=2, pcf_ncf_ttm=3, is_st=0,
    ))


def _quality(session, code, status, adjust_type="qfq"):
    session.add(DataQuality(
        code=code, trade_date=date(2026, 12, 16),
        source="baostock", adjust_type=adjust_type,
        quality_status=status,
    ))


def test_backtest_loader_requires_explicit_passed_quality(market_session):
    for code in ("sh600000", "sh600001", "sh600002"):
        _bar(market_session, code)
    _quality(market_session, "sh600000", "passed")
    _quality(market_session, "sh600001", "pending")
    market_session.commit()

    frame = data_loader.load_backtest_data(
        date(2026, 12, 16), date(2026, 12, 16),
        source="baostock", adjust_type="qfq",
    )
    assert frame["code"].tolist() == ["sh600000"]


def test_ml_walk_forward_loader_rejects_partial_quality_coverage(market_session):
    _bar(market_session, "sh600000")
    _bar(market_session, "sh600001")
    _quality(market_session, "sh600000", "passed")
    market_session.commit()

    # Normal research backtests may filter unapproved rows, but promotion
    # evidence must fail closed instead of treating a surviving subset as
    # proof that the complete input set passed quality checks.
    with pytest.raises(ValueError, match="行情质量覆盖不完整"):
        data_loader.load_backtest_data(
            date(2026, 12, 16), date(2026, 12, 16),
            source="baostock", adjust_type="qfq",
            require_complete_quality=True,
        )


def test_backtest_loader_rejects_mixed_passed_and_pending_quality(market_session):
    _bar(market_session, "sh600000")
    _quality(market_session, "sh600000", "passed")
    _quality(market_session, "sh600000", "pending")
    market_session.commit()

    with pytest.raises(ValueError, match="没有行情数据"):
        data_loader.load_backtest_data(
            date(2026, 12, 16), date(2026, 12, 16),
            source="baostock", adjust_type="qfq",
        )


def test_backtest_loader_excludes_unverified_valuation_snapshot(market_session):
    _bar(market_session, "sh600000", "qfq", 12.0)
    _bar(market_session, "sh600000", "none", 10.0)
    qfq_row = market_session.query(DailyBar).filter_by(
        code="sh600000", adjust_type="qfq"
    ).one()
    qfq_row.pe_ttm = qfq_row.pb_mrq = qfq_row.ps_ttm = None
    qfq_row.pcf_ncf_ttm = qfq_row.is_st = None
    _quality(market_session, "sh600000", "passed", "qfq")
    _quality(market_session, "sh600000", "pending", "none")
    market_session.commit()

    frame = data_loader.load_backtest_data(
        date(2026, 12, 16), date(2026, 12, 16),
        source="baostock", adjust_type="qfq",
    )
    assert len(frame) == 1
    assert frame.loc[0, "close"] == 12.0
    assert pd.isna(frame.loc[0, "pe_ttm"])
