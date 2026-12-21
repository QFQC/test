from datetime import date, timedelta

import pytest

from ashare.ml.model_lifecycle import ModelLifecycleError
from ashare.ml.model_lifecycle_nav import calculate_nav_metrics


def _rows(values):
    start = date(2026, 1, 5)
    return [{"trade_date": start + timedelta(days=i), "nav": value}
            for i, value in enumerate(values)]


def test_nav_metrics_require_minimum_observation_days():
    with pytest.raises(ModelLifecycleError, match="交易日不足"):
        calculate_nav_metrics(_rows([100, 101, 102]), closed_trades=1)


def test_nav_metrics_calculate_return_sharpe_and_drawdown():
    values = [100 + i for i in range(20)]
    values[12] = 105
    metrics = calculate_nav_metrics(_rows(values), closed_trades=7)
    assert metrics["observation_days"] == 20
    assert metrics["closed_trades"] == 7
    assert metrics["net_return"] == pytest.approx(values[-1] / values[0] - 1)
    assert metrics["max_drawdown"] > 0
    assert metrics["sharpe_ratio"] > 0


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf")])
def test_nav_metrics_reject_non_positive_or_non_finite_nav(bad):
    values = [100 + i for i in range(20)]
    values[10] = bad
    with pytest.raises(ModelLifecycleError, match="净值序列"):
        calculate_nav_metrics(_rows(values), closed_trades=1)



@pytest.mark.parametrize("duplicate_index", [1, 7, 19])
def test_nav_metrics_reject_duplicate_trading_dates(duplicate_index):
    rows = _rows([100 + i for i in range(20)])
    rows[duplicate_index]["trade_date"] = rows[0]["trade_date"]
    with pytest.raises(ModelLifecycleError, match="重复交易日"):
        calculate_nav_metrics(rows, closed_trades=7)


@pytest.mark.parametrize("bad", [None, "not-a-number", True, object()])
def test_nav_metrics_reject_malformed_nav_values(bad):
    rows = _rows([100 + i for i in range(20)])
    rows[10]["nav"] = bad
    with pytest.raises(ModelLifecycleError, match="无效数值"):
        calculate_nav_metrics(rows, closed_trades=7)


def test_nav_metrics_reject_malformed_trading_date():
    rows = _rows([100 + i for i in range(20)])
    rows[10]["trade_date"] = "not-a-date"
    with pytest.raises(ModelLifecycleError, match="交易日期"):
        calculate_nav_metrics(rows, closed_trades=7)

def test_nav_metrics_reject_invalid_closed_trade_count():
    with pytest.raises(ModelLifecycleError, match="平仓交易数"):
        calculate_nav_metrics(_rows([100 + i for i in range(20)]), closed_trades=True)


def test_reconstruct_daily_nav_uses_ledger_fills_and_quality_approved_prices():
    from datetime import datetime
    from decimal import Decimal
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from ashare.database import (
        Base, DataQuality, DailyBar, PaperAccount, PaperFill, PaperPosition,
        PaperLedgerEntry, PaperOrder, TradeCalendar,
    )
    from ashare.ml.model_lifecycle_nav import reconstruct_daily_nav

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    trade_day = date(2026, 12, 18)
    with factory() as session:
        session.add(TradeCalendar(
            market="cn", trade_date=trade_day, is_open=1, source="test",
        ))
        session.add(PaperAccount(
            id="paper-1", name="NAV test", currency="CNY",
            initial_cash=Decimal("10000"), cash_balance=Decimal("7993.99"),
            reserved_cash=Decimal("0"), status="active", version=3,
            created_at=datetime(2026, 12, 17), updated_at=datetime(2026, 12, 18),
            last_execution_date=trade_day,
        ))
        session.add(PaperLedgerEntry(
            id="ledger-open", account_id="paper-1", idempotency_key="account-opening:paper-1",
            event_type="deposit", reference_id="paper-1", amount=Decimal("10000"),
            balance_after=Decimal("10000"), created_at=datetime(2026, 12, 17),
        ))
        session.add(PaperOrder(
            id="order-1", account_id="paper-1", client_order_id="nav-buy-1",
            code="sh600000", side="buy", order_type="limit", quantity=100,
            limit_price=Decimal("10"), status="filled", filled_quantity=100,
            average_fill_price=Decimal("10"), cumulative_fees=Decimal("5"),
            reserved_amount=Decimal("0"), reason="test",
            created_at=datetime(2026, 12, 18), updated_at=datetime(2026, 12, 18),
        ))
        session.add(PaperPosition(
            account_id="paper-1", code="sh600000", quantity=100,
            sellable_quantity=0, average_cost=Decimal("10.05"),
            version=1, updated_at=datetime(2026, 12, 18),
        ))
        session.add(PaperFill(
            id="fill-1", account_id="paper-1", order_id="order-1",
            idempotency_key="paper-fill-1", code="sh600000", side="buy",
            trade_date=trade_day, quantity=100, price=Decimal("10"),
            gross_amount=Decimal("1000"), commission=Decimal("5"),
            stamp_duty=Decimal("0"), transfer_fee=Decimal("0.01"),
            slippage=Decimal("1.00"), net_cash_change=Decimal("-1006.01"),
            market_snapshot_id="sh600000:2026-12-18:baostock:tushare",
            created_at=datetime(2026, 12, 18),
        ))
        session.add(PaperLedgerEntry(
            id="ledger-buy", account_id="paper-1",
            idempotency_key="paper-ledger:order-1:2026-12-18",
            event_type="buy_fill", reference_id="order-1",
            amount=Decimal("-1006.01"), balance_after=Decimal("8993.99"),
            created_at=datetime(2026, 12, 18),
        ))
        # A later withdrawal must not invalidate a prior day's NAV rebuild.
        session.add(PaperLedgerEntry(
            id="ledger-future-withdrawal", account_id="paper-1",
            idempotency_key="future-withdrawal-1", event_type="withdrawal",
            reference_id="withdrawal-1", amount=Decimal("-1000"),
            balance_after=Decimal("7993.99"), created_at=datetime(2026, 12, 19),
        ))
        session.add(DailyBar(
            code="sh600000", trade_date=trade_day, open=8, high=8.16,
            low=7.84, close=8, volume=10000, amount=100000,
            source="baostock", adjust_type="qfq", quality_status="passed",
        ))
        session.add(DailyBar(
            code="sh600000", trade_date=trade_day, open=10, high=10.2,
            low=9.8, close=10, volume=10000, amount=100000,
            source="baostock", adjust_type="none", quality_status="passed",
        ))
        session.add(DataQuality(
            code="sh600000", trade_date=trade_day, source="baostock",
            adjust_type="qfq", quality_status="passed",
        ))
        session.add(DataQuality(
            code="sh600000", trade_date=trade_day, source="baostock",
            adjust_type="none", quality_status="passed",
        ))
        session.commit()
        result = reconstruct_daily_nav(
            session, account_id="paper-1", trade_date=trade_day,
            limit_source="tushare",
        )
        assert result["cash"] == Decimal("8993.99")
        assert result["market_value"] == Decimal("1000")
        assert result["nav"] == Decimal("9993.99")
        assert len(result["input_sha256"]) == 64
        assert len(result["ledger_sha256"]) == 64
        assert result["closed_trades"] == 0
        position = session.get(PaperPosition, ("paper-1", "sh600000"))
        position.quantity = 200
        session.commit()
        with pytest.raises(ModelLifecycleError, match="持仓表"):
            reconstruct_daily_nav(session, account_id="paper-1", trade_date=trade_day, limit_source="tushare")
        position.quantity = 100
        session.commit()
        fill = session.get(PaperFill, "fill-1")
        fill.gross_amount = Decimal("999")
        session.commit()
        with pytest.raises(ModelLifecycleError, match="行情或涨跌停数据源"):
            reconstruct_daily_nav(session, account_id="paper-1", trade_date=trade_day)
        fill.gross_amount = Decimal("1000")
        fill.market_snapshot_id = "sh600000:2026-12-18:tushare:tushare"
        session.commit()
        with pytest.raises(ModelLifecycleError, match="数据源"):
            reconstruct_daily_nav(session, account_id="paper-1", trade_date=trade_day)
        fill.market_snapshot_id = "sh600000:2026-12-18:baostock:baostock"
        session.commit()
        fill.code = "sh000001"
        session.commit()
        with pytest.raises(ModelLifecycleError, match="账户、股票或方向"):
            reconstruct_daily_nav(session, account_id="paper-1", trade_date=trade_day)
        fill.code = "sh600000"
        fill.side = "sell"
        session.commit()
        with pytest.raises(ModelLifecycleError, match="账户、股票或方向"):
            reconstruct_daily_nav(session, account_id="paper-1", trade_date=trade_day)
        fill.side = "buy"
        session.commit()
        order = session.get(PaperOrder, "order-1")
        order.created_at = datetime(2026, 12, 19)
        session.commit()
        with pytest.raises(ModelLifecycleError, match="早于所属订单创建时间"):
            reconstruct_daily_nav(session, account_id="paper-1", trade_date=trade_day)
        order.created_at = datetime(2026, 12, 18)
        session.commit()
        adjusted_bar = session.query(DailyBar).filter_by(
            code="sh600000", trade_date=trade_day,
            source="baostock", adjust_type="qfq",
        ).one()
        adjusted_bar.quality_status = "failed"
        session.commit()
        with pytest.raises(ModelLifecycleError, match="质量未通过"):
            reconstruct_daily_nav(session, account_id="paper-1", trade_date=trade_day)
    engine.dispose()


def test_reconstruct_daily_nav_fails_closed_on_corporate_action():
    from datetime import datetime
    from decimal import Decimal
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from ashare.database import Base, PaperAccount, PaperLedgerEntry
    from ashare.ml.model_lifecycle_nav import reconstruct_daily_nav

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        session.add(PaperAccount(
            id="paper-2", name="NAV corporate action", currency="CNY",
            initial_cash=Decimal("10000"), cash_balance=Decimal("10000"),
            reserved_cash=Decimal("0"), status="active", version=1,
            created_at=datetime(2026, 12, 17), updated_at=datetime(2026, 12, 18),
        ))
        session.add(PaperLedgerEntry(
            id="ledger-open-corp", account_id="paper-2",
            idempotency_key="account-opening:paper-2", event_type="deposit",
            reference_id="paper-2", amount=Decimal("10000"),
            balance_after=Decimal("10000"), created_at=datetime(2026, 12, 17),
        ))
        session.add(PaperLedgerEntry(
            id="ledger-corp", account_id="paper-2", idempotency_key="corp-action-1",
            event_type="corporate_action", reference_id="sh600000",
            amount=Decimal("1"), balance_after=Decimal("10000"),
            created_at=datetime(2026, 12, 18),
        ))
        session.commit()
        with pytest.raises(ModelLifecycleError, match="公司行动"):
            reconstruct_daily_nav(
                session, account_id="paper-2", trade_date=date(2026, 12, 18),
            )
    engine.dispose()


def test_adjustment_factor_history_requires_every_open_trade_date():
    from unittest.mock import Mock
    from ashare.ml.model_lifecycle_nav import _assert_no_unhandled_adjustment_event

    first = date(2026, 12, 14)
    middle = date(2026, 12, 15)
    last = date(2026, 12, 16)
    session = Mock()
    session.execute.side_effect = [
        Mock(scalars=Mock(return_value=Mock(all=Mock(return_value=[first, middle, last])))),
        Mock(mappings=Mock(return_value=Mock(all=Mock(return_value=[
            {"trade_date": first, "adjusted_close": 10, "raw_close": 10},
            {"trade_date": last, "adjusted_close": 10, "raw_close": 10},
        ])))),
    ]
    with pytest.raises(ModelLifecycleError, match="覆盖不完整"):
        _assert_no_unhandled_adjustment_event(
            session, code="sh600000", start_date=first, end_date=last,
            source="baostock",
        )


def test_rollout_nav_metrics_filters_snapshots_before_rollout_start():
    from datetime import date, timedelta
    from unittest.mock import Mock
    from ashare.ml.model_lifecycle_nav import load_rollout_nav_metrics

    start = date(2026, 11, 1)
    rows = [
        {"trade_date": start + timedelta(days=index), "nav": 10000 + index * 10}
        for index in range(20)
    ]
    session = Mock()
    session.execute.side_effect = [
        Mock(mappings=Mock(return_value=Mock(all=Mock(return_value=rows)))),
        Mock(scalar_one_or_none=Mock(return_value="paper-1")),
        Mock(mappings=Mock(return_value=Mock(all=Mock(return_value=[])))),
    ]

    metrics = load_rollout_nav_metrics(
        session, owner_id="owner-1", pool_id="a" * 16,
        horizon_days=5, candidate_version_id=123, start_date=start,
    )

    first_params = session.execute.call_args_list[0].args[1]
    fill_params = session.execute.call_args_list[2].args[1]
    assert first_params["start_date"] == start
    assert fill_params["latest_nav_date"] == rows[-1]["trade_date"]
    assert metrics["observation_days"] == 20


def test_existing_nav_snapshot_values_must_match_reconstructed_evidence(monkeypatch):
    from decimal import Decimal
    from unittest.mock import Mock
    from ashare.ml import model_lifecycle_nav as nav

    reconstructed = {
        "trade_date": date(2026, 12, 18),
        "cash": Decimal("100.00"),
        "market_value": Decimal("200.00"),
        "nav": Decimal("300.00"),
        "fingerprint": "a" * 64,
    }
    existing = {
        "account_id": "paper-1",
        "source": "baostock",
        "adjust_type": "none",
        "input_sha256": "a" * 64,
        "cash_balance": Decimal("100.00"),
        "market_value": Decimal("200.00"),
        "nav": Decimal("301.00"),
    }
    session = Mock()
    session.execute.side_effect = [
        Mock(scalar_one_or_none=Mock(return_value="paper-1")),
        Mock(mappings=Mock(return_value=Mock(one_or_none=Mock(return_value=existing)))),
    ]
    monkeypatch.setattr(nav, "reconstruct_daily_nav", lambda *args, **kwargs: reconstructed)

    with pytest.raises(ModelLifecycleError, match="净值快照"):
        nav.persist_rollout_nav(
            session, owner_id="owner-1", pool_id="a" * 16,
            horizon_days=5, candidate_version_id=123,
            account_id="paper-1", trade_date=date(2026, 12, 18),
        )


def test_reconstruct_daily_nav_does_not_accept_an_older_matching_ledger_balance():
    from datetime import datetime
    from decimal import Decimal
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from ashare.database import Base, PaperAccount, PaperLedgerEntry
    from ashare.ml.model_lifecycle_nav import reconstruct_daily_nav

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        session.add(PaperAccount(
            id="paper-ledger-corrupt", name="NAV ledger integrity",
            currency="CNY", initial_cash=Decimal("1000"),
            cash_balance=Decimal("950"), reserved_cash=Decimal("0"),
            status="active", version=1,
            created_at=datetime(2026, 12, 17),
            updated_at=datetime(2026, 12, 18),
        ))
        session.add_all([
            PaperLedgerEntry(
                id="ledger-opening", account_id="paper-ledger-corrupt",
                idempotency_key="account-opening:paper-ledger-corrupt",
                event_type="deposit", reference_id="paper-ledger-corrupt",
                amount=Decimal("1000"), balance_after=Decimal("1000"),
                created_at=datetime(2026, 12, 17),
            ),
            PaperLedgerEntry(
                id="ledger-withdrawal", account_id="paper-ledger-corrupt",
                idempotency_key="withdrawal-1", event_type="withdrawal",
                reference_id="withdrawal-1", amount=Decimal("-100"),
                balance_after=Decimal("900"),
                created_at=datetime(2026, 12, 18, 10),
            ),
            PaperLedgerEntry(
                id="ledger-deposit", account_id="paper-ledger-corrupt",
                idempotency_key="deposit-2", event_type="deposit",
                reference_id="deposit-2", amount=Decimal("100"),
                balance_after=Decimal("950"),
                created_at=datetime(2026, 12, 18, 10),
            ),
        ])
        session.commit()

        with pytest.raises(ModelLifecycleError, match="现金账本余额不一致"):
            reconstruct_daily_nav(
                session, account_id="paper-ledger-corrupt",
                trade_date=date(2026, 12, 18),
            )
    engine.dispose()


def test_reconstruct_daily_nav_rejects_unbalanced_non_opening_cash_event():
    from datetime import datetime
    from decimal import Decimal
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from ashare.database import Base, PaperAccount, PaperLedgerEntry
    from ashare.ml.model_lifecycle_nav import reconstruct_daily_nav

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        session.add(PaperAccount(
            id="paper-opening-drift", name="NAV opening ledger drift",
            currency="CNY", initial_cash=Decimal("1000"),
            cash_balance=Decimal("1000"), reserved_cash=Decimal("0"),
            status="active", version=1,
            created_at=datetime(2026, 12, 17),
            updated_at=datetime(2026, 12, 18),
        ))
        session.add_all([
            PaperLedgerEntry(
                id="ledger-opening-valid", account_id="paper-opening-drift",
                idempotency_key="account-opening:paper-opening-drift",
                event_type="deposit", reference_id="paper-opening-drift",
                amount=Decimal("1000"), balance_after=Decimal("1000"),
                created_at=datetime(2026, 12, 17),
            ),
            PaperLedgerEntry(
                id="ledger-unexplained-deposit", account_id="paper-opening-drift",
                idempotency_key="manual-deposit-without-approved-flow",
                event_type="deposit", reference_id="external-adjustment",
                amount=Decimal("50"), balance_after=Decimal("1050"),
                created_at=datetime(2026, 12, 18),
            ),
        ])
        session.commit()

        with pytest.raises(ModelLifecycleError, match="非开户资金变动"):
            reconstruct_daily_nav(
                session, account_id="paper-opening-drift",
                trade_date=date(2026, 12, 18),
            )
    engine.dispose()
