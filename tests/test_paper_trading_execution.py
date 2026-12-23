from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest


@pytest.fixture(autouse=True)
def _seed_default_paper_security(reset_global_test_database):
    """Seed the valid security master required by every paper-order test."""
    from ashare.database import SessionLocal, Stock

    with SessionLocal() as session, session.begin():
        for code, name, market in (
            ("sh600000", "浦发银行", "sh"),
            ("sz000001", "平安银行", "sz"),
        ):
            stock = session.get(Stock, code)
            if stock is None:
                session.add(Stock(
                    code=code, name=name, market=market,
                    listing_status="listed", source="test",
                ))
            else:
                stock.listing_status = "listed"

from ashare.paper_trading.service import evaluate_daily_limit_fill


def _order(side="buy", limit="10", quantity=500, filled=0):
    return {
        "side": side,
        "order_type": "limit",
        "quantity": quantity,
        "filled_quantity": filled,
        "limit_price": Decimal(limit),
        "created_at": datetime(2026, 12, 18, 15, 0),
    }


def _bar(**overrides):
    result = {
        "open": "9.90",
        "high": "10.20",
        "low": "9.80",
        "close": "10.00",
        "volume": 100000,
        "upper_limit": "10.90",
        "lower_limit": "8.90",
        "quality_status": "passed",
        "adjust_type": "none",
        "security_status": "active",
        "source": "trusted_vendor",
    }
    result.update(overrides)
    return result


def test_daily_limit_buy_uses_open_when_open_better_than_limit():
    result = evaluate_daily_limit_fill(
        _order(), _bar(), date(2026, 12, 19)
    )
    assert result["quantity"] == 500
    assert result["price"] == "9.9000"
    assert result["execution_policy"] == "daily_bar_limit_v1"


def test_daily_limit_buy_fills_at_limit_when_low_crosses_limit():
    result = evaluate_daily_limit_fill(
        _order(limit="10"), _bar(open="10.10", low="9.95"), date(2026, 12, 19)
    )
    assert result["price"] == "10.0000"


def test_daily_limit_sell_uses_open_when_open_better_than_limit():
    result = evaluate_daily_limit_fill(
        _order(side="sell", limit="10"), _bar(open="10.10"), date(2026, 12, 19)
    )
    assert result["price"] == "10.1000"


def test_daily_limit_order_does_not_fill_without_price_crossing():
    result = evaluate_daily_limit_fill(
        _order(), _bar(open="10.10", low="10.05", close="10.10"), date(2026, 12, 19)
    )
    assert result is None


def test_daily_limit_order_rejects_unverified_or_adjusted_market_data():
    with pytest.raises(ValueError, match="质量检查通过"):
        evaluate_daily_limit_fill(
            _order(), _bar(quality_status="pending"), date(2026, 12, 19)
        )
    with pytest.raises(ValueError, match="质量检查通过"):
        evaluate_daily_limit_fill(
            _order(), _bar(adjust_type="qfq"), date(2026, 12, 19)
        )


def test_daily_limit_order_cannot_use_same_day_or_prior_bar():
    with pytest.raises(ValueError, match="创建日之后"):
        evaluate_daily_limit_fill(
            _order(), _bar(), date(2026, 12, 18)
        )


def test_daily_limit_order_respects_volume_participation_and_lot_size():
    result = evaluate_daily_limit_fill(
        _order(quantity=1000), _bar(volume=2500), date(2026, 12, 19),
        max_participation_rate=Decimal("0.05"),
    )
    assert result["quantity"] == 100


def test_daily_limit_order_does_not_fill_locked_limit_up_or_down():
    assert evaluate_daily_limit_fill(
        _order(), _bar(open="10.90", high="10.90", low="10.90", close="10.90"),
        date(2026, 12, 19),
    ) is None
    assert evaluate_daily_limit_fill(
        _order(side="sell", limit="8.90"),
        _bar(open="8.90", high="8.90", low="8.90", close="8.90"),
        date(2026, 12, 19),
    ) is None


def test_market_snapshot_loader_requires_unadjusted_bar_and_matching_limit_sources():
    from ashare.database import DailyBar, DailyPriceLimit, SessionLocal
    from ashare.paper_trading.service import load_paper_market_snapshot

    day = date(2026, 12, 19)
    with SessionLocal() as session:
        with session.begin():
            session.add(DailyBar(
                code="sh600000", trade_date=day,
                open=9.9, high=10.2, low=9.8, close=10.0,
                volume=100000, amount=1000000, source="trusted_bars",
                adjust_type="none", quality_status="passed",
            ))
            session.add(DailyPriceLimit(
                code="sh600000", trade_date=day, source="trusted_limits",
                upper_limit=Decimal("10.90"), lower_limit=Decimal("8.90"),
                security_status="active",
            ))

    snapshot = load_paper_market_snapshot(
        "sh600000", day, bar_source="trusted_bars",
        limit_source="trusted_limits",
    )
    assert snapshot["quality_status"] == "passed"
    assert snapshot["adjust_type"] == "none"
    assert snapshot["upper_limit"] == "10.9000"
    assert snapshot["security_status"] == "active"


def test_market_snapshot_loader_fails_closed_when_limit_snapshot_missing():
    from ashare.database import DailyBar, SessionLocal
    from ashare.paper_trading.service import load_paper_market_snapshot

    day = date(2026, 12, 19)
    with SessionLocal() as session:
        with session.begin():
            session.add(DailyBar(
                code="sh600000", trade_date=day,
                open=9.9, high=10.2, low=9.8, close=10.0,
                volume=100000, amount=1000000, source="trusted_bars",
                adjust_type="none", quality_status="passed",
            ))
    assert load_paper_market_snapshot(
        "sh600000", day, bar_source="trusted_bars",
        limit_source="trusted_limits",
    ) is None


def test_paper_execution_service_is_exposed_and_requires_explicit_data_sources():
    from ashare.paper_trading.service import execute_paper_orders_for_day
    from datetime import date
    with pytest.raises(ValueError, match="来源"):
        execute_paper_orders_for_day(date(2026, 12, 19), bar_source="", limit_source="limits")


def _seed_paper_execution_calendar(day, is_open=True):
    from ashare.database import SessionLocal, TradeCalendar
    from sqlalchemy import select

    with SessionLocal() as session, session.begin():
        record = session.scalar(select(TradeCalendar).where(
            TradeCalendar.market == "cn",
            TradeCalendar.trade_date == day,
        ))
        if record is None:
            session.add(TradeCalendar(
                market="cn", trade_date=day, is_open=int(bool(is_open)),
                source="paper_test_calendar",
            ))
        else:
            record.is_open = int(bool(is_open))
            record.source = "paper_test_calendar"


def _seed_paper_execution_market(day):
    from ashare.database import (
        DailyBar, DailyPriceLimit, PaperOrder, SessionLocal, Stock, TradeCalendar,
    )
    with SessionLocal() as session, session.begin():
        if session.get(Stock, "sh600000") is None:
            session.add(Stock(code="sh600000", name="浦发银行", market="sh", listing_status="listed", source="test"))

        # Keep execution fixtures deterministic when CI runs on the same date
        # as the hard-coded synthetic market day. A limit order must predate
        # its execution bar (T+1); orders created by this test before seeding
        # are therefore normalized to the previous day only when necessary.
        execution_day_start = datetime.combine(day, datetime.min.time())
        session.query(PaperOrder).filter(
            PaperOrder.status.in_(("pending", "partially_filled")),
            PaperOrder.created_at >= execution_day_start,
        ).update(
            {
                PaperOrder.created_at: execution_day_start - timedelta(seconds=1),
            },
            synchronize_session=False,
        )

        session.add(TradeCalendar(
            market="cn", trade_date=day, is_open=1,
            source="paper_test_calendar",
        ))
        session.add(DailyBar(
            code="sh600000", trade_date=day,
            open=9.90, high=10.20, low=9.80, close=10.00,
            volume=100000, amount=1000000, source="paper_test_bars",
            adjust_type="none", quality_status="passed",
        ))
        session.add(DailyPriceLimit(
            code="sh600000", trade_date=day, source="paper_test_limits",
            upper_limit=Decimal("10.90"), lower_limit=Decimal("8.90"),
            security_status="active",
        ))


def test_paper_buy_execution_commits_fill_cash_ledger_and_t1_position_atomically():
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_account,
        get_order, list_fills, list_ledger, list_positions, submit_limit_order,
    )

    account = create_account("paper-execution-buy", "100000")
    account_id = account["account_id"]
    submitted = submit_limit_order(account_id, "buy-001", "sh600000", "buy", 500, "10.00")
    # Exercise the real execution path with immutable model attribution already
    # persisted on the order; every generated fill must inherit the exact tuple.
    from ashare.database import PaperOrder, SessionLocal
    with SessionLocal() as session, session.begin():
        order = session.get(PaperOrder, submitted["order_id"])
        order.model_version_id = 42
        order.model_comparison_run_id = 9
        order.model_comparison_role = "candidate"
    day = date(2026, 12, 20)
    _seed_paper_execution_market(day)

    result = execute_paper_orders_for_day(
        day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    assert result["orders"][0]["status"] == "filled"
    order = get_order(result["orders"][0]["order_id"])
    assert order["filled_quantity"] == 500
    assert order["status"] == "filled"
    fills = list_fills(account_id)
    assert len(fills) == 1
    assert fills[0]["model_version_id"] == 42
    assert fills[0]["model_comparison_run_id"] == 9
    assert fills[0]["model_comparison_role"] == "candidate"
    assert Decimal(get_account(account_id)["reserved_cash"]) == Decimal("0")
    position = list_positions(account_id)[0]
    assert position["quantity"] == 500
    assert position["sellable_quantity"] == 0
    assert any(row["event_type"] == "buy_fill" for row in list_ledger(account_id))

    replay = execute_paper_orders_for_day(
        day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    assert replay["processed"] == 0
    assert len(list_fills(account_id)) == 1


def test_paper_t1_rollover_unlocks_prior_day_buys_but_not_same_day_buys():
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, list_positions,
        submit_limit_order,
    )

    account_id = create_account("paper-execution-t1", "100000")["account_id"]
    submit_limit_order(account_id, "buy-t1", "sh600000", "buy", 500, "10.00")
    buy_day = date(2026, 12, 20)
    _seed_paper_execution_market(buy_day)
    execute_paper_orders_for_day(
        buy_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    assert list_positions(account_id)[0]["sellable_quantity"] == 0

    next_day = date(2026, 12, 21)
    _seed_paper_execution_calendar(next_day)
    execute_paper_orders_for_day(
        next_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    assert list_positions(account_id)[0]["sellable_quantity"] == 500

    # Replaying the earlier buy date after a later execution must fail closed;
    # it must not overwrite the current T+1 sellable inventory.
    with pytest.raises(ValueError, match="单调递增"):
        execute_paper_orders_for_day(
            buy_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
            account_id=account_id,
        )
    assert list_positions(account_id)[0]["sellable_quantity"] == 500


def test_global_execution_does_not_roll_forward_shadow_account_t1_inventory(monkeypatch):
    from ashare.database import PaperAccount, PaperPosition, SessionLocal
    from ashare.paper_trading import service

    normal_id = service.create_account("paper-global-normal", "100000")["account_id"]
    shadow_id = service.create_account("paper-global-shadow", "100000")["account_id"]
    disabled_id = service.create_account("paper-global-disabled", "100000")["account_id"]
    with SessionLocal() as session, session.begin():
        session.get(PaperAccount, disabled_id).status = "disabled"
        for account_id in (normal_id, shadow_id, disabled_id):
            session.add(PaperPosition(
                account_id=account_id,
                code="sh600000",
                quantity=100,
                sellable_quantity=0,
                average_cost=Decimal("10.0000"),
                version=1,
                updated_at=datetime.now(),
            ))

    # Simulate a candidate account bound to an active shadow rollout. The
    # portfolio-wide executor must exclude it from both watermark and T+1
    # inventory mutations while still processing ordinary accounts.
    monkeypatch.setattr(
        service, "_active_shadow_rollout_account_ids",
        lambda _session: {shadow_id},
    )
    day = date(2026, 12, 21)
    _seed_paper_execution_calendar(day)
    result = service.execute_paper_orders_for_day(
        day, bar_source="paper_test_bars", limit_source="paper_test_limits",
    )
    assert result["processed"] == 0

    with SessionLocal() as session:
        positions = {
            row.account_id: row.sellable_quantity
            for row in session.query(PaperPosition).filter(
                PaperPosition.account_id.in_((normal_id, shadow_id, disabled_id))
            ).all()
        }
    assert positions[normal_id] == 100
    assert positions[shadow_id] == 0
    assert positions[disabled_id] == 0


def test_paper_account_reconciliation_reports_clean_account_and_detects_reserve_mismatch():
    from ashare.database import PaperAccount, SessionLocal
    from ashare.paper_trading.service import (
        create_account, reconcile_paper_account,
    )

    account_id = create_account("paper-reconcile", "100000")["account_id"]
    report = reconcile_paper_account(account_id)
    assert report["status"] == "consistent"
    assert report["read_only"] is True
    assert report["discrepancy_count"] == 0

    with SessionLocal() as session:
        with session.begin():
            account = session.get(PaperAccount, account_id)
            account.reserved_cash = Decimal("1.00")

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "reserved_cash_mismatch"
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_detects_cash_ledger_running_balance_drift():
    from ashare.database import PaperLedgerEntry, SessionLocal
    from ashare.paper_trading.service import create_account, reconcile_paper_account

    account_id = create_account("paper-ledger-balance-reconcile", "100000")["account_id"]
    with SessionLocal() as session:
        with session.begin():
            entry = session.query(PaperLedgerEntry).filter_by(
                account_id=account_id, event_type="deposit"
            ).one()
            entry.balance_after = Decimal("99999.0000")

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "cash_ledger_running_balance_mismatch"
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_detects_position_quantity_drift():
    from ashare.database import PaperPosition, SessionLocal
    from ashare.paper_trading.service import create_account, reconcile_paper_account

    account_id = create_account("paper-position-reconcile", "100000")["account_id"]
    with SessionLocal() as session:
        with session.begin():
            session.add(PaperPosition(
                account_id=account_id,
                code="sh600000",
                quantity=100,
                sellable_quantity=0,
                average_cost=Decimal("10.0000"),
                version=1,
                updated_at=datetime.now(),
            ))

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "position_fill_quantity_mismatch"
        and item["security_code"] == "sh600000"
        and item["position_quantity"] == 100
        and item["fill_quantity"] == 0
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_detects_sellable_quantity_out_of_range():
    from ashare.database import PaperPosition, SessionLocal, engine
    from ashare.paper_trading.service import create_account, reconcile_paper_account

    account_id = create_account("paper-sellable-reconcile", "100000")["account_id"]
    with SessionLocal() as session:
        with session.begin():
            session.add(PaperPosition(
                account_id=account_id,
                code="sh600000",
                quantity=100,
                sellable_quantity=50,
                average_cost=Decimal("10.0000"),
                version=1,
                updated_at=datetime.now(),
            ))

    # Simulate out-of-band database corruption while preserving the normal
    # schema constraint for all application writes.
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA ignore_check_constraints=ON")
        try:
            connection.exec_driver_sql(
                "UPDATE paper_positions SET sellable_quantity = 150 "
                "WHERE account_id = ? AND code = ?",
                (account_id, "sh600000"),
            )
        finally:
            # Restore pooled connection state for subsequent tests.
            connection.exec_driver_sql("PRAGMA ignore_check_constraints=OFF")

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "position_sellable_quantity_out_of_range"
        and item["security_code"] == "sh600000"
        and item["quantity"] == 100
        and item["sellable_quantity"] == 150
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_rebuilds_cash_from_ledger_amounts():
    from sqlalchemy import select

    from ashare.database import PaperAccount, PaperLedgerEntry, SessionLocal
    from ashare.paper_trading.service import create_account, reconcile_paper_account

    account_id = create_account("paper-cash-ledger-reconcile", "100000")["account_id"]
    with SessionLocal() as session:
        with session.begin():
            account = session.get(PaperAccount, account_id)
            account.cash_balance = Decimal("100001.00")
            opening = session.scalar(
                select(PaperLedgerEntry).where(
                    PaperLedgerEntry.account_id == account_id,
                    PaperLedgerEntry.event_type == "deposit",
                )
            )
            opening.balance_after = Decimal("100001.00")

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "cash_ledger_balance_mismatch"
        and item["ledger_rebuilt_balance"] == "100000.0000"
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_detects_fill_ledger_drift():
    from ashare.database import PaperLedgerEntry, SessionLocal
    from ashare.paper_trading.service import create_account, reconcile_paper_account

    account_id = create_account("paper-fill-ledger-reconcile", "100000")["account_id"]
    with SessionLocal() as session:
        with session.begin():
            # A fill posting with no matching order/fill must not be silently
            # accepted merely because the account-level cash total still matches.
            session.add(PaperLedgerEntry(
                id="paper-fill-ledger-drift",
                account_id=account_id,
                idempotency_key="paper-fill-ledger-drift-key",
                event_type="buy_fill",
                reference_id="missing-order",
                amount=Decimal("-100.0000"),
                balance_after=Decimal("99900.0000"),
                created_at=datetime.now(),
            ))

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "orphan_fill_ledger_entry"
        and item["order_id"] == "missing-order"
        for item in report["discrepancies"]
    )


def test_paper_account_cannot_resume_when_reconciliation_is_inconsistent():
    from ashare.database import PaperAccount, SessionLocal
    from ashare.paper_trading.service import (
        create_account, set_account_enabled,
    )

    account_id = create_account("paper-freeze-mismatch", "100000")["account_id"]
    set_account_enabled(account_id, False)
    with SessionLocal() as session:
        with session.begin():
            account = session.get(PaperAccount, account_id)
            account.reserved_cash = Decimal("1.00")

    with pytest.raises(ValueError, match="账务存在差异"):
        set_account_enabled(account_id, True)

    with SessionLocal() as session:
        account = session.get(PaperAccount, account_id)
        assert account.status == "disabled"


def test_cancel_order_fails_closed_on_negative_buy_reservation():
    from sqlalchemy import select
    from ashare.database import PaperLedgerEntry, PaperOrder, SessionLocal
    from ashare.paper_trading.service import (
        cancel_order, create_account, get_account, get_order, submit_limit_order,
    )

    account_id = create_account("paper-cancel-negative-reserve", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "cancel-negative-reserve-001",
        "sh600000", "buy", 500, "10.00",
    )
    reserved_before = Decimal(get_account(account_id)["reserved_cash"])
    with SessionLocal() as session, session.begin():
        order = session.get(PaperOrder, submitted["order_id"])
        order.reserved_amount = Decimal("-1.0000")

    with pytest.raises(ValueError, match="资金预留账务不一致"):
        cancel_order(submitted["order_id"])

    assert get_order(submitted["order_id"])["status"] == "pending"
    assert Decimal(get_account(account_id)["reserved_cash"]) == reserved_before
    with SessionLocal() as session:
        release_entries = session.scalars(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account_id,
            PaperLedgerEntry.idempotency_key == f"order-release:{submitted['order_id']}",
        )).all()
    assert release_entries == []


def test_paper_execution_fails_closed_on_invalid_buy_order_reservation():
    from ashare.database import PaperOrder, SessionLocal
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_account,
        get_order, list_fills, list_ledger, reconcile_paper_account,
        submit_limit_order,
    )

    account_id = create_account("paper-execution-negative-reserve", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "execution-negative-reserve-001",
        "sh600000", "buy", 500, "10.00",
    )
    reserved_before = Decimal(get_account(account_id)["reserved_cash"])
    with SessionLocal() as session, session.begin():
        order = session.get(PaperOrder, submitted["order_id"])
        order.reserved_amount = Decimal("-1.0000")

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "order_reservation_invalid"
        and item["order_id"] == submitted["order_id"]
        for item in report["discrepancies"]
    )

    day = date(2026, 12, 20)
    _seed_paper_execution_market(day)
    with pytest.raises(ValueError, match="预留金额无效"):
        execute_paper_orders_for_day(
            day, bar_source="paper_test_bars",
            limit_source="paper_test_limits", account_id=account_id,
        )

    assert get_order(submitted["order_id"])["status"] == "pending"
    assert Decimal(get_account(account_id)["reserved_cash"]) == reserved_before
    assert list_fills(account_id) == []
    assert not any(row["event_type"] == "buy_fill" for row in list_ledger(account_id))


def test_paper_execution_watermark_rejects_older_date_with_active_orders():
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_order,
        submit_limit_order,
    )

    account_id = create_account("paper-watermark-order", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "watermark-order-001", "sh600000", "buy", 500, "10.00"
    )
    first_day = date(2026, 12, 20)
    _seed_paper_execution_market(first_day)
    execute_paper_orders_for_day(
        first_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    next_day = date(2026, 12, 21)
    _seed_paper_execution_calendar(next_day)
    execute_paper_orders_for_day(
        next_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    with pytest.raises(ValueError, match="单调递增"):
        execute_paper_orders_for_day(
            first_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
            account_id=account_id,
        )
    assert get_order(submitted["order_id"])["filled_quantity"] == 500


def test_paper_sell_execution_uses_only_t1_sellable_shares():
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_order,
        list_positions, submit_limit_order,
    )

    account_id = create_account("paper-execution-sell", "100000")["account_id"]
    submit_limit_order(account_id, "buy-for-sell", "sh600000", "buy", 500, "10.00")
    buy_day = date(2026, 12, 20)
    _seed_paper_execution_market(buy_day)
    buy_result = execute_paper_orders_for_day(
        buy_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    assert buy_result["orders"][0]["status"] == "filled"

    sell_day = date(2026, 12, 21)
    _seed_paper_execution_calendar(sell_day)
    execute_paper_orders_for_day(
        sell_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    submit_limit_order(account_id, "sell-next-day", "sh600000", "sell", 500, "9.50")
    fill_day = date(2026, 12, 22)
    _seed_paper_execution_market(fill_day)
    sell_result = execute_paper_orders_for_day(
        fill_day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    assert sell_result["orders"][0]["status"] == "filled"
    assert list_positions(account_id)[0]["quantity"] == 0
    assert get_order(sell_result["orders"][0]["order_id"])["filled_quantity"] == 500


def test_partial_buy_fill_keeps_only_remaining_reservation_and_cancel_releases_it():
    from ashare.paper_trading.service import (
        cancel_order, create_account, execute_paper_orders_for_day,
        get_account, get_order, submit_limit_order,
    )

    account_id = create_account("paper-partial-buy", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "partial-buy-001", "sh600000", "buy", 500, "10.00"
    )
    original_reserved = Decimal(get_account(account_id)["reserved_cash"])
    day = date(2026, 12, 20)
    _seed_paper_execution_market(day)
    from ashare.database import DailyBar, SessionLocal
    with SessionLocal() as session, session.begin():
        bar = session.scalar(
            __import__("sqlalchemy").select(DailyBar).where(
                DailyBar.code == "sh600000",
                DailyBar.trade_date == day,
                DailyBar.source == "paper_test_bars",
                DailyBar.adjust_type == "none",
            )
        )
        bar.volume = 2500

    result = execute_paper_orders_for_day(
        day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id,
    )
    assert result["orders"][0]["status"] == "partially_filled"
    order = get_order(submitted["order_id"])
    assert order["filled_quantity"] == 100
    remaining_reserved = Decimal(get_account(account_id)["reserved_cash"])
    assert Decimal("0") < remaining_reserved < original_reserved

    cancelled = cancel_order(submitted["order_id"])
    assert cancelled["status"] == "cancelled"
    assert Decimal(get_account(account_id)["reserved_cash"]) == Decimal("0")


def test_paper_buy_fill_rejects_costs_above_order_reservation_even_with_free_cash():
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_account,
        get_order, list_fills, list_ledger, submit_limit_order,
    )

    account_id = create_account("paper-underreserved-fill", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "underreserved-fill-001",
        "sh600000", "buy", 500, "10.00",
    )
    before = get_account(account_id)
    reserved_before = Decimal(before["reserved_cash"])
    day = date(2026, 12, 20)
    _seed_paper_execution_market(day)

    # An execution-time 10% slippage charge exceeds the zero-slippage
    # reservation. Ample unrelated account cash must not hide that deficit.
    with pytest.raises(ValueError, match="超过订单原始预留金额"):
        execute_paper_orders_for_day(
            day, bar_source="paper_test_bars",
            limit_source="paper_test_limits", account_id=account_id,
            slippage_rate=Decimal("0.1"),
        )

    order = get_order(submitted["order_id"])
    after = get_account(account_id)
    assert order["status"] == "pending"
    assert order["filled_quantity"] == 0
    assert Decimal(after["cash_balance"]) == Decimal(before["cash_balance"])
    assert Decimal(after["reserved_cash"]) == reserved_before
    assert list_fills(account_id) == []
    assert not any(item["event_type"] == "buy_fill" for item in list_ledger(account_id))



def test_cancel_order_locks_account_and_scope_before_order(monkeypatch):
    from types import SimpleNamespace
    from ashare.paper_trading import service

    order = SimpleNamespace(
        id="order-lock-order", account_id="paper-lock-order",
        status="pending", side="sell", reserved_amount=Decimal("0"),
        version=1, reject_reason=None, updated_at=None,
    )
    account = SimpleNamespace(
        id="paper-lock-order", version=1, status="active",
        reserved_cash=Decimal("0"), cash_balance=Decimal("1000"),
        updated_at=None,
    )
    events = []

    class Result:
        def one_or_none(self):
            return self.value

        def __init__(self, value):
            self.value = value

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        class Transaction:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def begin(self):
            return self.Transaction()

        def get(self, model, key):
            events.append("initial_order_read")
            return order

        def scalars(self, statement):
            if statement.column_descriptions[0]["entity"] is service.PaperAccount:
                events.append("account_for_update")
                assert statement._for_update_arg is not None
                return Result(account)
            events.append("order_for_update")
            assert statement._for_update_arg is not None
            return Result(order)

        def execute(self, statement):
            events.append("write")
            return SimpleNamespace(rowcount=1)

        def flush(self):
            events.append("flush")

    monkeypatch.setattr(service, "SessionLocal", lambda: Session())
    monkeypatch.setattr(service, "_assert_paired_cancel_scope", lambda *args, **kwargs: events.append("scope_lock"))
    monkeypatch.setattr(service, "_order_dict", lambda item: {"id": item.id, "status": item.status})

    result = service.cancel_order("order-lock-order")

    assert result == {"id": "order-lock-order", "status": "cancelled"}
    assert events[:4] == [
        "initial_order_read", "account_for_update", "scope_lock", "order_for_update",
    ]
    assert events.count("write") == 2



def test_paper_order_cancellation_does_not_mislabel_rejection_and_is_idempotent():
    from ashare.paper_trading.service import (
        cancel_order, create_account, get_order, list_ledger, submit_limit_order,
    )

    account_id = create_account("paper-cancel-reason", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "cancel-reason-001", "sh600000", "buy", 100, "10.00"
    )
    first = cancel_order(submitted["order_id"])
    second = cancel_order(submitted["order_id"])

    assert first["status"] == "cancelled"
    assert first["reject_reason"] is None
    assert second["status"] == "cancelled"
    assert second["version"] == first["version"]
    releases = [
        item for item in list_ledger(account_id)
        if item["event_type"] == "reservation_release"
    ]
    assert len(releases) == 1
    assert get_order(submitted["order_id"])["reject_reason"] is None



def test_concurrent_cash_movement_same_idempotency_key_replays_after_account_lock(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from ashare.database import engine
    import ashare.paper_trading.service as service
    from ashare.paper_trading.service import apply_cash_movement, create_account, get_account, list_ledger

    if engine.dialect.name != "mysql":
        pytest.skip("并发 current-read 语义需要 MySQL 8/InnoDB")

    account_id = create_account("paper-cash-idempotency-race", "100000")["account_id"]
    barrier = Barrier(2)
    original_session_local = service.SessionLocal

    class FirstReadBarrierSession:
        def __init__(self):
            self.inner = original_session_local()
            self.waited = False

        def __enter__(self):
            self.inner.__enter__()
            return self

        def __exit__(self, *args):
            return self.inner.__exit__(*args)

        def scalar(self, statement, *args, **kwargs):
            result = self.inner.scalar(statement, *args, **kwargs)
            if not self.waited:
                self.waited = True
                barrier.wait(timeout=10)
            return result

        def __getattr__(self, name):
            return getattr(self.inner, name)

    monkeypatch.setattr(service, "SessionLocal", FirstReadBarrierSession)

    def submit():
        return apply_cash_movement(
            account_id, "cash-race-key-001", "deposit", "25.00"
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))

    assert sorted(item["idempotent_replay"] for item in results) == [False, True]
    assert Decimal(get_account(account_id)["cash_balance"]) == Decimal("100025.0000")
    deposits = [
        item for item in list_ledger(account_id)
        if item["event_type"] == "deposit" and item["reference_id"] == "cash-race-key-001"
    ]
    assert len(deposits) == 1


def test_paper_account_can_be_frozen_and_only_resumed_after_clean_reconciliation():
    from ashare.paper_trading.service import (
        create_account, get_account, set_account_enabled,
    )

    account_id = create_account("paper-freeze-lifecycle", "100000")["account_id"]
    disabled = set_account_enabled(account_id, False)
    assert disabled["status"] == "disabled"
    assert get_account(account_id)["status"] == "disabled"

    enabled = set_account_enabled(account_id, True)
    assert enabled["status"] == "active"



def test_paper_account_reconciliation_detects_fill_order_identity_drift():
    from ashare.database import PaperFill, PaperOrder, SessionLocal
    from ashare.paper_trading.service import create_account, reconcile_paper_account

    account_id = create_account("paper-fill-identity-reconcile", "100000")["account_id"]
    order_id = "paper-fill-identity-order"
    with SessionLocal() as session:
        with session.begin():
            session.add(PaperOrder(
                id=order_id,
                account_id=account_id,
                client_order_id="identity-check-001",
                code="sh600000",
                side="buy",
                order_type="limit",
                quantity=100,
                limit_price=Decimal("10.0000"),
                status="pending",
                filled_quantity=0,
                average_fill_price=Decimal("0"),
                cumulative_fees=Decimal("0"),
                reserved_amount=Decimal("0"),
                reason="",
                version=1,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            ))
            session.flush()
            session.add(PaperFill(
                id="paper-fill-identity-drift",
                account_id=account_id,
                order_id=order_id,
                idempotency_key="paper-fill-identity-drift-key",
                code="sz000001",
                side="sell",
                trade_date=date(2026, 12, 19),
                quantity=100,
                price=Decimal("10.0000"),
                gross_amount=Decimal("1000.0000"),
                commission=Decimal("5.0000"),
                stamp_duty=Decimal("5.0000"),
                transfer_fee=Decimal("0.0100"),
                slippage=Decimal("0"),
                net_cash_change=Decimal("994.9900"),
                market_snapshot_id=None,
                created_at=datetime.now(),
            ))

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "fill_order_identity_mismatch"
        and item["fill_id"] == "paper-fill-identity-drift"
        and item["order_id"] == order_id
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_detects_fill_amount_arithmetic_drift():
    from ashare.database import PaperFill, PaperOrder, SessionLocal
    from ashare.paper_trading.service import create_account, reconcile_paper_account

    account_id = create_account("paper-fill-arithmetic-reconcile", "100000")["account_id"]
    order_id = "paper-fill-arithmetic-order"
    with SessionLocal() as session:
        with session.begin():
            session.add(PaperOrder(
                id=order_id, account_id=account_id,
                client_order_id="arithmetic-check-001",
                code="sh600000", side="buy", order_type="limit",
                quantity=100, limit_price=Decimal("10.0000"),
                status="filled", filled_quantity=100,
                average_fill_price=Decimal("10.0000"),
                cumulative_fees=Decimal("5.1000"),
                reserved_amount=Decimal("0"), reason="",
                version=2, created_at=datetime.now(), updated_at=datetime.now(),
            ))
            session.flush()
            session.add(PaperFill(
                id="paper-fill-arithmetic-drift", account_id=account_id,
                order_id=order_id, idempotency_key="paper-fill-arithmetic-drift-key",
                code="sh600000", side="buy", trade_date=date(2026, 12, 19),
                quantity=100, price=Decimal("10.0000"),
                gross_amount=Decimal("999.0000"),
                commission=Decimal("5.0000"), stamp_duty=Decimal("0"),
                transfer_fee=Decimal("0.1000"), slippage=Decimal("0"),
                net_cash_change=Decimal("-1005.1000"),
                market_snapshot_id=None, created_at=datetime.now(),
            ))

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "fill_amount_arithmetic_mismatch"
        and item["fill_id"] == "paper-fill-arithmetic-drift"
        for item in report["discrepancies"]
    )


def test_paper_order_expiry_releases_buy_reservation_and_is_idempotent(monkeypatch):
    from datetime import datetime
    from ashare.paper_trading.service import (
        create_account, expire_paper_orders_for_day, get_account, get_order,
        list_ledger, submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-expiry-buy", "100000")["account_id"]
    expires_on = date(2026, 12, 19)
    submitted = submit_limit_order(
        account_id, "expiry-buy-001", "sh600000", "buy", 500, "10.00",
        expires_on=expires_on,
    )
    assert submitted["expires_on"] == expires_on.isoformat()
    assert Decimal(get_account(account_id)["reserved_cash"]) > 0

    _seed_paper_execution_calendar(date(2026, 12, 20))
    first = expire_paper_orders_for_day(date(2026, 12, 20), account_id=account_id)
    second = expire_paper_orders_for_day(date(2026, 12, 20), account_id=account_id)

    expired = get_order(submitted["order_id"])
    assert first["expired_count"] == 1
    assert second["expired_count"] == 0
    assert expired["status"] == "expired"
    assert expired["filled_quantity"] == 0
    assert Decimal(expired["reserved_amount"]) == 0
    assert Decimal(get_account(account_id)["reserved_cash"]) == 0
    releases = [
        item for item in list_ledger(account_id)
        if item["event_type"] == "reservation_release"
    ]
    assert len(releases) == 1

    # Retrying the original idempotency key after its expiry returns the
    # original terminal order instead of rejecting the stale expires_on date.
    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 22, 10, 0),
    )
    retry = submit_limit_order(
        account_id, "expiry-buy-001", "sh600000", "buy", 500, "10.00",
        expires_on=expires_on,
    )
    assert retry["order_id"] == submitted["order_id"]
    assert retry["status"] == "expired"


def test_partial_paper_order_expires_after_valid_through_date_and_keeps_fills(monkeypatch):
    from datetime import datetime
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_account, get_order,
        submit_limit_order,
    )
    import ashare.paper_trading.service as service
    from ashare.database import DailyBar, SessionLocal

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-expiry-partial", "100000")["account_id"]
    expires_on = date(2026, 12, 20)
    submitted = submit_limit_order(
        account_id, "expiry-partial-001", "sh600000", "buy", 500, "10.00",
        expires_on=expires_on,
    )
    _seed_paper_execution_market(expires_on)
    with SessionLocal() as session, session.begin():
        bar = session.scalar(
            __import__("sqlalchemy").select(DailyBar).where(
                DailyBar.code == "sh600000",
                DailyBar.trade_date == expires_on,
                DailyBar.source == "paper_test_bars",
                DailyBar.adjust_type == "none",
            )
        )
        bar.volume = 2500

    valid_day = execute_paper_orders_for_day(
        expires_on, bar_source="paper_test_bars",
        limit_source="paper_test_limits", account_id=account_id,
    )
    assert valid_day["expired_count"] == 0
    assert valid_day["orders"][0]["status"] == "partially_filled"
    before_expiry = get_order(submitted["order_id"])
    assert before_expiry["filled_quantity"] == 100
    assert Decimal(get_account(account_id)["reserved_cash"]) > 0

    next_day = date(2026, 12, 21)
    _seed_paper_execution_calendar(next_day)
    next_day = execute_paper_orders_for_day(
        next_day, bar_source="paper_test_bars",
        limit_source="paper_test_limits", account_id=account_id,
    )
    after_expiry = get_order(submitted["order_id"])
    assert next_day["expired_count"] == 1
    assert after_expiry["status"] == "expired"
    assert after_expiry["filled_quantity"] == 100
    assert Decimal(after_expiry["reserved_amount"]) == 0
    assert Decimal(get_account(account_id)["reserved_cash"]) == 0


def test_paper_order_expiry_releases_sell_share_reservation(monkeypatch):
    from datetime import datetime
    from ashare.database import PaperPosition, SessionLocal
    from ashare.paper_trading.service import (
        create_account, expire_paper_orders_for_day, get_order,
        submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-expiry-sell", "100000")["account_id"]
    with SessionLocal() as session, session.begin():
        session.add(PaperPosition(
            account_id=account_id, code="sh600000",
            quantity=500, sellable_quantity=500,
            average_cost=Decimal("10.00"), version=1,
        ))
    expires_on = date(2026, 12, 19)
    first = submit_limit_order(
        account_id, "expiry-sell-001", "sh600000", "sell", 500, "10.00",
        expires_on=expires_on,
    )
    _seed_paper_execution_calendar(date(2026, 12, 20))
    expire_paper_orders_for_day(date(2026, 12, 20), account_id=account_id)
    second = submit_limit_order(
        account_id, "expiry-sell-002", "sh600000", "sell", 500, "10.00",
        expires_on=date(2026, 12, 21),
    )

    assert get_order(first["order_id"])["status"] == "expired"
    assert second["status"] == "pending"


def test_stale_paper_execution_cannot_expire_orders_or_release_reservations(monkeypatch):
    from datetime import datetime
    from ashare.database import PaperAccount, SessionLocal
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_account, get_order,
        submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-expiry-stale-worker", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "expiry-stale-001", "sh600000", "buy", 100, "10.00",
        expires_on=date(2026, 12, 19),
    )
    with SessionLocal() as session, session.begin():
        account = session.get(PaperAccount, account_id)
        account.last_execution_date = date(2026, 12, 22)

    _seed_paper_execution_calendar(date(2026, 12, 20))
    with pytest.raises(ValueError, match="拒绝在过期前处理历史日期"):
        execute_paper_orders_for_day(
            date(2026, 12, 20), bar_source="paper_test_bars",
            limit_source="paper_test_limits", account_id=account_id,
        )

    assert get_order(submitted["order_id"])["status"] == "pending"
    assert Decimal(get_account(account_id)["reserved_cash"]) > 0


def test_disabled_paper_account_preserves_expired_order_reservations(monkeypatch):
    from datetime import datetime
    import ashare.paper_trading.service as service
    from ashare.paper_trading.service import (
        create_account, expire_paper_orders_for_day, get_account,
        get_order, set_account_enabled, submit_limit_order,
    )

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-expiry-frozen", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "expiry-frozen-001", "sh600000", "buy", 100, "10.00",
        expires_on=date(2026, 12, 19),
    )
    reserved = Decimal(get_account(account_id)["reserved_cash"])
    set_account_enabled(account_id, False)

    _seed_paper_execution_calendar(date(2026, 12, 20))
    result = expire_paper_orders_for_day(date(2026, 12, 20), account_id=account_id)

    assert result["expired_count"] == 0
    assert get_order(submitted["order_id"])["status"] == "pending"
    assert Decimal(get_account(account_id)["reserved_cash"]) == reserved


def test_good_till_cancelled_paper_order_has_no_implicit_expiry(monkeypatch):
    from datetime import datetime
    from ashare.paper_trading.service import (
        create_account, expire_paper_orders_for_day, get_order,
        submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-expiry-gtc", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "expiry-gtc-001", "sh600000", "buy", 100, "10.00"
    )

    _seed_paper_execution_calendar(date(2030, 1, 1))
    result = expire_paper_orders_for_day(date(2030, 1, 1), account_id=account_id)

    assert result["expired_count"] == 0
    assert get_order(submitted["order_id"])["status"] == "pending"
    assert get_order(submitted["order_id"])["expires_on"] is None


def test_new_paper_order_rejects_expiry_on_or_before_submission_date(monkeypatch):
    from datetime import datetime
    from ashare.paper_trading.service import create_account, submit_limit_order
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-expiry-invalid", "100000")["account_id"]

    with pytest.raises(ValueError, match="必须晚于订单提交日期"):
        submit_limit_order(
            account_id, "expiry-invalid-001", "sh600000", "buy", 100, "10.00",
            expires_on=date(2026, 12, 18),
        )


def test_expiring_multiple_orders_for_one_account_is_atomic_and_releases_all_reserves(monkeypatch):
    from datetime import datetime
    from ashare.paper_trading.service import (
        create_account, expire_paper_orders_for_day, get_account,
        get_order, submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-expiry-multiple", "100000")["account_id"]
    orders = [
        submit_limit_order(
            account_id, f"expiry-multiple-{index}", "sh600000",
            "buy", 100, "10.00", expires_on=date(2026, 12, 19),
        )
        for index in range(2)
    ]

    _seed_paper_execution_calendar(date(2026, 12, 20))
    result = expire_paper_orders_for_day(date(2026, 12, 20), account_id=account_id)

    assert result["expired_count"] == 2
    assert all(get_order(item["order_id"])["status"] == "expired" for item in orders)
    assert Decimal(get_account(account_id)["reserved_cash"]) == 0


def test_paper_order_rejection_releases_buy_reservation_and_is_idempotent(monkeypatch):
    from datetime import datetime
    from ashare.paper_trading.service import (
        create_account, get_account, get_order, list_ledger,
        reject_order, submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-reject-buy", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "reject-buy-001", "sh600000", "buy", 500, "10.00"
    )
    assert Decimal(get_account(account_id)["reserved_cash"]) > 0

    first = reject_order(submitted["order_id"], "模拟风控拒绝")
    second = reject_order(submitted["order_id"], "重复拒绝请求")

    assert first["status"] == "rejected"
    assert first["reject_reason"] == "模拟风控拒绝"
    assert second["version"] == first["version"]
    assert second["reject_reason"] == first["reject_reason"]
    assert Decimal(first["reserved_amount"]) == 0
    assert Decimal(get_account(account_id)["reserved_cash"]) == 0
    releases = [
        item for item in list_ledger(account_id)
        if item["event_type"] == "reservation_release"
    ]
    assert len(releases) == 1
    assert get_order(submitted["order_id"])["status"] == "rejected"


def test_partial_paper_order_rejection_preserves_fills_and_releases_remainder(monkeypatch):
    from datetime import datetime
    from ashare.database import DailyBar, SessionLocal
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_account, get_order,
        list_fills, reject_order, submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-reject-partial", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "reject-partial-001", "sh600000", "buy", 500, "10.00"
    )
    day = date(2026, 12, 20)
    _seed_paper_execution_market(day)
    with SessionLocal() as session, session.begin():
        bar = session.scalar(
            __import__("sqlalchemy").select(DailyBar).where(
                DailyBar.code == "sh600000",
                DailyBar.trade_date == day,
                DailyBar.source == "paper_test_bars",
                DailyBar.adjust_type == "none",
            )
        )
        bar.volume = 2500

    execution = execute_paper_orders_for_day(
        day, bar_source="paper_test_bars",
        limit_source="paper_test_limits", account_id=account_id,
    )
    assert execution["orders"][0]["status"] == "partially_filled"
    assert get_order(submitted["order_id"])["filled_quantity"] == 100

    rejected = reject_order(submitted["order_id"], "模拟交易规则拒绝剩余数量")

    assert rejected["status"] == "rejected"
    assert rejected["filled_quantity"] == 100
    assert len(list_fills(account_id, order_id=submitted["order_id"])) == 1
    assert Decimal(rejected["reserved_amount"]) == 0
    assert Decimal(get_account(account_id)["reserved_cash"]) == 0


def test_paper_order_rejection_releases_sell_share_reservation(monkeypatch):
    from datetime import datetime
    from ashare.database import PaperPosition, SessionLocal
    from ashare.paper_trading.service import (
        create_account, get_order, reject_order, submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-reject-sell", "100000")["account_id"]
    with SessionLocal() as session, session.begin():
        session.add(PaperPosition(
            account_id=account_id, code="sh600000",
            quantity=500, sellable_quantity=500,
            average_cost=Decimal("10.00"), version=1,
        ))
    first = submit_limit_order(
        account_id, "reject-sell-001", "sh600000", "sell", 500, "10.00"
    )
    reject_order(first["order_id"], "模拟卖单拒绝")
    second = submit_limit_order(
        account_id, "reject-sell-002", "sh600000", "sell", 500, "10.00"
    )

    assert get_order(first["order_id"])["status"] == "rejected"
    assert second["status"] == "pending"


def test_paper_execution_requires_open_calendar_before_expiry_mutation(monkeypatch):
    from datetime import datetime
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_account, get_order,
        submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-calendar-guard", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "calendar-guard-001", "sh600000", "buy", 100, "10.00",
        expires_on=date(2026, 12, 19),
    )
    trade_day = date(2026, 12, 20)

    with pytest.raises(ValueError, match="交易日历缺失"):
        execute_paper_orders_for_day(
            trade_day, bar_source="paper_test_bars",
            limit_source="paper_test_limits", account_id=account_id,
        )
    assert get_order(submitted["order_id"])["status"] == "pending"
    reserved = Decimal(get_account(account_id)["reserved_cash"])
    assert reserved > 0

    _seed_paper_execution_calendar(trade_day, is_open=False)
    with pytest.raises(ValueError, match="不是 A 股交易日"):
        execute_paper_orders_for_day(
            trade_day, bar_source="paper_test_bars",
            limit_source="paper_test_limits", account_id=account_id,
        )
    assert get_order(submitted["order_id"])["status"] == "pending"
    assert Decimal(get_account(account_id)["reserved_cash"]) == reserved


def test_paper_reconciliation_detects_terminal_order_reservation_drift(monkeypatch):
    from datetime import datetime
    from ashare.database import PaperOrder, SessionLocal
    from ashare.paper_trading.service import (
        create_account, reconcile_paper_account, reject_order, submit_limit_order,
    )
    import ashare.paper_trading.service as service

    monkeypatch.setattr(
        service, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 15, 0),
    )
    account_id = create_account("paper-terminal-reservation-drift", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "terminal-reservation-drift-001",
        "sh600000", "buy", 100, "10.00",
    )
    reject_order(submitted["order_id"], "test rejection")

    with SessionLocal() as session, session.begin():
        order = session.get(PaperOrder, submitted["order_id"])
        order.reserved_amount = Decimal("1.0000")

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "terminal_order_reservation_not_released"
        and item["order_id"] == submitted["order_id"]
        for item in report["discrepancies"]
    )


def test_paper_reconciliation_detects_compensating_duplicate_fill_ledger_entries():
    from ashare.database import PaperLedgerEntry, SessionLocal
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, reconcile_paper_account,
        submit_limit_order,
    )

    account_id = create_account("paper-compensating-ledger-drift", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "compensating-ledger-001", "sh600000", "buy", 500, "10.00"
    )
    trade_day = date(2026, 12, 20)
    _seed_paper_execution_market(trade_day)
    execute_paper_orders_for_day(
        trade_day,
        bar_source="paper_test_bars",
        limit_source="paper_test_limits",
        account_id=account_id,
    )

    canonical_key = f"paper-ledger:{submitted['order_id']}:{trade_day.isoformat()}"
    with SessionLocal() as session, session.begin():
        canonical = session.query(PaperLedgerEntry).filter_by(
            idempotency_key=canonical_key
        ).one()
        # Keep the order-level sum unchanged while corrupting the one-to-one
        # posting: the original row is offset by an unexpected extra row.
        canonical.amount += Decimal("10.0000")
        session.add(PaperLedgerEntry(
            id="compensating-duplicate-ledger-entry",
            account_id=account_id,
            idempotency_key="paper-ledger:unexpected-compensating-entry",
            event_type="buy_fill",
            reference_id=canonical.reference_id,
            amount=Decimal("-10.0000"),
            balance_after=canonical.balance_after,
            created_at=canonical.created_at,
        ))

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    codes = {item["code"] for item in report["discrepancies"]}
    assert "fill_ledger_entry_mismatch" in codes
    assert "unexpected_fill_ledger_entry" in codes


def test_paper_reconciliation_detects_order_average_fill_price_drift():
    from ashare.database import PaperOrder, SessionLocal
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, reconcile_paper_account,
        submit_limit_order,
    )

    account_id = create_account("paper-average-fill-drift", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "average-fill-drift-001", "sh600000", "buy", 500, "10.00"
    )
    trade_day = date(2026, 12, 20)
    _seed_paper_execution_market(trade_day)
    execute_paper_orders_for_day(
        trade_day,
        bar_source="paper_test_bars",
        limit_source="paper_test_limits",
        account_id=account_id,
    )

    with SessionLocal() as session, session.begin():
        order = session.get(PaperOrder, submitted["order_id"])
        order.average_fill_price = Decimal("9.0000")

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "order_average_fill_price_mismatch"
        and item["order_id"] == submitted["order_id"]
        for item in report["discrepancies"]
    )


def test_multiple_partial_fills_recompute_average_from_all_fill_gross_amounts():
    from ashare.database import DailyBar, SessionLocal
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_order,
        reconcile_paper_account, submit_limit_order,
    )
    from sqlalchemy import select

    account_id = create_account("paper-multi-fill-average-rounding", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "multi-fill-average-rounding-001",
        "sh600000", "buy", 300, "10.1000",
    )
    prices = ("10.0000", "10.0001", "10.0000")
    for offset, price in enumerate(prices):
        trade_day = date(2026, 12, 20 + offset)
        _seed_paper_execution_market(trade_day)
        with SessionLocal() as session, session.begin():
            bar = session.scalar(select(DailyBar).where(
                DailyBar.code == "sh600000",
                DailyBar.trade_date == trade_day,
                DailyBar.source == "paper_test_bars",
                DailyBar.adjust_type == "none",
            ))
            bar.open = Decimal(price)
            bar.high = Decimal("10.2000")
            bar.low = Decimal("9.8000")
            bar.close = Decimal(price)
            # Five percent participation yields exactly one 100-share lot.
            bar.volume = 2000

        result = execute_paper_orders_for_day(
            trade_day,
            bar_source="paper_test_bars",
            limit_source="paper_test_limits",
            account_id=account_id,
        )
        assert result["orders"][0]["filled_quantity"] == 100

    order = get_order(submitted["order_id"])
    assert order["filled_quantity"] == 300
    assert order["average_fill_price"] == "10.0000"
    report = reconcile_paper_account(account_id)
    assert report["status"] == "consistent"


def test_paper_reconciliation_flags_invalid_order_and_fill_sides():
    from ashare.database import PaperFill, PaperOrder, engine
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, reconcile_paper_account,
        submit_limit_order,
    )

    account_id = create_account("paper-invalid-side-reconcile", "100000")["account_id"]
    submitted = submit_limit_order(
        account_id, "invalid-side-reconcile-001", "sh600000", "buy", 500, "10.00"
    )
    trade_day = date(2026, 12, 20)
    _seed_paper_execution_market(trade_day)
    execute_paper_orders_for_day(
        trade_day,
        bar_source="paper_test_bars",
        limit_source="paper_test_limits",
        account_id=account_id,
    )

    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA ignore_check_constraints=ON")
        connection.commit()
        try:
            with connection.begin():
                connection.execute(
                    PaperOrder.__table__.update()
                    .where(PaperOrder.id == submitted["order_id"])
                    .values(side="hold")
                )
                connection.execute(
                    PaperFill.__table__.update()
                    .where(PaperFill.order_id == submitted["order_id"])
                    .values(side="hold")
                )
        finally:
            connection.exec_driver_sql("PRAGMA ignore_check_constraints=OFF")
            connection.commit()

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    codes = {item["code"] for item in report["discrepancies"]}
    assert "order_side_invalid" in codes
    assert "fill_side_invalid" in codes


@pytest.mark.parametrize(
    "parameter,bad_value",
    [
        ("max_participation_rate", True),
        ("max_participation_rate", "not-a-number"),
        ("max_participation_rate", float("nan")),
        ("max_participation_rate", float("inf")),
        ("max_participation_rate", 0),
        ("max_participation_rate", 1.01),
        ("commission_rate", True),
        ("commission_rate", "not-a-number"),
        ("commission_rate", float("nan")),
        ("commission_rate", float("inf")),
        ("commission_rate", -0.01),
        ("commission_rate", 0.11),
        ("stamp_duty_rate", True),
        ("stamp_duty_rate", "not-a-number"),
        ("stamp_duty_rate", float("nan")),
        ("stamp_duty_rate", float("inf")),
        ("stamp_duty_rate", -0.01),
        ("stamp_duty_rate", 0.11),
        ("transfer_fee_rate", True),
        ("transfer_fee_rate", "not-a-number"),
        ("transfer_fee_rate", float("nan")),
        ("transfer_fee_rate", float("inf")),
        ("transfer_fee_rate", -0.01),
        ("transfer_fee_rate", 0.11),
    ],
)
def test_paper_execution_rejects_invalid_rate_parameters(parameter, bad_value):
    from ashare.paper_trading.service import execute_paper_orders_for_day

    with pytest.raises(ValueError):
        execute_paper_orders_for_day(
            date(2026, 12, 21),
            bar_source="paper_test_bars",
            limit_source="paper_test_limits",
            **{parameter: bad_value},
        )


def test_paper_execution_rejects_invalid_minimum_commission_as_value_error():
    from ashare.paper_trading.service import execute_paper_orders_for_day

    with pytest.raises(ValueError):
        execute_paper_orders_for_day(
            date(2026, 12, 21),
            bar_source="paper_test_bars",
            limit_source="paper_test_limits",
            min_commission=True,
        )



def test_no_limit_ipo_session_ignores_reference_marker_and_allows_daily_bar_fill():
    bar = _bar(
        open="15.00", high="16.00", low="14.00", close="15.00",
        upper_limit="10.00", lower_limit="10.00",
        security_status="no_limit",
    )
    result = evaluate_daily_limit_fill(
        _order(limit="15.50"), bar, date(2026, 12, 19),
    )
    assert result is not None
    assert result["price"] == "15.0000"
    assert result["execution_policy"] == "daily_bar_no_limit_v1"


def test_no_limit_ipo_one_price_bar_is_not_mistaken_for_locked_limit():
    bar = _bar(
        open="25.00", high="25.00", low="25.00", close="25.00",
        upper_limit="10.00", lower_limit="10.00",
        security_status="no_limit",
    )
    result = evaluate_daily_limit_fill(
        _order(limit="25.00"), bar, date(2026, 12, 19),
    )
    assert result is not None
    assert result["price"] == "25.0000"


def test_paper_execution_applies_configured_slippage_to_cash_and_fill():
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, get_account,
        list_fills, reconcile_paper_account, submit_limit_order,
    )
    account_id = create_account("paper-execution-slippage", "100000")["account_id"]
    submit_limit_order(
        account_id, "buy-slippage-001", "sh600000", "buy", 500, "10.00",
        slippage_rate=Decimal("0.001"),
    )
    day = date(2026, 12, 22)
    _seed_paper_execution_market(day)
    execute_paper_orders_for_day(
        day, bar_source="paper_test_bars", limit_source="paper_test_limits",
        account_id=account_id, slippage_rate=Decimal("0.001"),
    )
    fill = list_fills(account_id)[0]
    gross = Decimal(fill["gross_amount"])
    slippage = Decimal(fill["slippage"])
    commission = Decimal(fill["commission"])
    stamp_duty = Decimal(fill["stamp_duty"])
    transfer_fee = Decimal(fill["transfer_fee"])
    assert slippage == (gross * Decimal("0.001")).quantize(Decimal("0.0001"))
    expected_cash = Decimal("100000") - gross - commission - stamp_duty - transfer_fee - slippage
    assert Decimal(get_account(account_id)["cash_balance"]) == expected_cash

    # Reconciliation must use the same cash arithmetic as execution and NAV:
    # slippage is included in the persisted net cash change.
    reconciliation = reconcile_paper_account(account_id)
    assert reconciliation["status"] == "consistent"
    assert reconciliation["discrepancy_count"] == 0


def test_rollout_order_scope_blocks_manual_orders_for_shadow_account():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope

    class Result:
        def scalar_one_or_none(self):
            return 123
        def mappings(self):
            return self
        def one_or_none(self):
            return None

    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement, params):
            sql = str(statement)
            if "FROM ml_stock_pool_paired_comparison_accounts" in sql:
                return Result()
            if "COALESCE(candidate_version_id,0)" in sql:
                assert params == {"account": "paper-1"}
                return Result()
            assert "ml_stock_pool_model_lifecycle" in sql
            assert params == {"account": "paper-1", "candidate": 123}
            return Result()

    with pytest.raises(ValueError, match="禁止手动"):
        _assert_rollout_manual_mutation_scope(Session(), "paper-1", None)
    _assert_rollout_manual_mutation_scope(Session(), "paper-1", 123)
    with pytest.raises(ValueError, match="灰度候选"):
        _assert_rollout_manual_mutation_scope(Session(), "paper-1", 124)


def test_legacy_rollout_binding_without_candidate_fails_closed():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope

    class Result:
        def scalar_one_or_none(self):
            return 0
        def mappings(self):
            return self
        def one_or_none(self):
            return None

    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement, params):
            return Result()

    with pytest.raises(ValueError, match="缺少候选版本绑定"):
        _assert_rollout_manual_mutation_scope(Session(), "paper-legacy", None)


def test_rollout_order_scope_rejects_candidate_without_active_binding():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope

    class Result:
        def scalar_one_or_none(self):
            return None
        def mappings(self):
            return self
        def one_or_none(self):
            return None

    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement, params):
            return Result()

    with pytest.raises(ValueError, match="不匹配"):
        _assert_rollout_manual_mutation_scope(Session(), "paper-1", 123)


def test_rollout_order_scope_allows_ordinary_unbound_sqlite_account():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope

    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    _assert_rollout_manual_mutation_scope(Session(), "paper-1", None)


def test_candidate_paper_execution_requires_an_account_scope():
    from datetime import date
    from ashare.paper_trading.service import execute_paper_orders_for_day

    with pytest.raises(ValueError, match="专用账户"):
        execute_paper_orders_for_day(
            date(2026, 12, 21), bar_source="baostock",
            limit_source="baostock", rollout_candidate_version_id=123,
        )


def test_unscoped_execution_cannot_process_active_shadow_account(monkeypatch):
    from types import SimpleNamespace
    from datetime import date
    from ashare.paper_trading import service

    class Result:
        def __init__(self, value):
            self.value = value
        def scalar_one_or_none(self):
            return self.value
        def mappings(self):
            return self
        def one_or_none(self):
            return None

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement, params):
            if "FROM ml_stock_pool_paired_comparison_accounts" in str(statement):
                return Result(None)
            if "COALESCE(candidate_version_id,0)" in str(statement):
                return Result(123)
            return Result(123)

    monkeypatch.setattr(service, "SessionLocal", lambda: Session())
    with pytest.raises(ValueError, match="禁止手动"):
        service.execute_paper_orders_for_day(
            date(2026, 12, 21), bar_source="baostock",
            limit_source="baostock", account_id="paper-1",
        )


def test_pending_order_can_be_cancelled_after_account_is_disabled():
    from ashare.paper_trading.service import (
        cancel_order, create_account, get_account, get_order,
        set_account_enabled, submit_limit_order,
    )

    account_id = create_account("paper-disabled-cancel", "100000")["account_id"]
    order = submit_limit_order(
        account_id, "disabled-cancel-001", "sh600000",
        "buy", 100, "10.00",
    )
    set_account_enabled(account_id, False)

    cancelled = cancel_order(order["order_id"])

    assert cancelled["status"] == "cancelled"
    assert get_order(order["order_id"])["status"] == "cancelled"
    account = get_account(account_id)
    assert Decimal(account["reserved_cash"]) == Decimal("0")


def test_ended_rollout_account_stays_locked_until_candidate_orders_are_cancelled():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope

    class Result:
        def __init__(self, value):
            self.value = value
        def scalar_one_or_none(self):
            return self.value
        def scalar_one(self):
            return self.value
        def mappings(self):
            return self
        def one_or_none(self):
            return None

    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement, params):
            sql = str(statement)
            if "FROM ml_stock_pool_paired_comparison_accounts" in sql:
                return Result(None)
            if "COALESCE(candidate_version_id,0)" in sql:
                return Result(123)
            if "ml_stock_pool_model_lifecycle" in sql:
                return Result(None)
            return Result(2)

    with pytest.raises(ValueError, match="已结束或不处于活动灰度"):
        _assert_rollout_manual_mutation_scope(Session(), "paper-1", None)


def test_candidate_executor_rejects_unattributed_order():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_candidate_order_attribution

    for reason in (
        "manual order",
        "manual note stock-pool-model:123; forged suffix",
    ):
        with pytest.raises(ValueError, match="结构化归因缺失/不匹配订单"):
            _assert_candidate_order_attribution(
                SimpleNamespace(reason=reason, model_version_id=None, model_comparison_run_id=None, model_comparison_role=None), 123,
            )
    _assert_candidate_order_attribution(
        SimpleNamespace(reason="stock-pool-model:123; automated candidate rebalance", model_version_id=123, model_comparison_run_id=None, model_comparison_role="candidate"),
        123,
    )


def test_candidate_order_submission_requires_exact_candidate_tag():
    from ashare.paper_trading.service import submit_limit_order

    with pytest.raises(ValueError, match="精确候选版本归因标记"):
        submit_limit_order(
            "paper-1", "candidate-untagged-001", "sh600000",
            "buy", 100, "10.00",
            reason="automated order without candidate tag",
            rollout_candidate_version_id=123,
        )


def test_ended_rollout_account_remains_locked_after_pending_orders_are_cleared():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope

    class Result:
        def __init__(self, value):
            self.value = value
        def scalar_one_or_none(self):
            return self.value
        def scalar_one(self):
            return self.value
        def mappings(self):
            return self
        def one_or_none(self):
            return None

    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement, params):
            sql = str(statement)
            if "FROM ml_stock_pool_paired_comparison_accounts" in sql:
                return Result(None)
            if "COALESCE(candidate_version_id,0)" in sql:
                return Result(123)
            if "ml_stock_pool_model_lifecycle" in sql:
                return Result(None)
            return Result(0)

    with pytest.raises(ValueError, match="已结束或不处于活动灰度"):
        _assert_rollout_manual_mutation_scope(Session(), "paper-ended", None)


def test_concurrent_duplicate_order_is_replayed_after_account_lock(monkeypatch):
    from types import SimpleNamespace
    from contextlib import nullcontext
    from ashare.paper_trading import service

    existing = SimpleNamespace(
        code="sh600000", side="buy", quantity=100,
        limit_price=Decimal("10.0000"), order_type="limit",
        reason="", expires_on=None, model_version_id=None,
        model_comparison_run_id=None, model_comparison_role=None, strategy_signal_id=None,
    )
    scalar_calls = []
    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return nullcontext()
        def scalar(self, statement):
            scalar_calls.append(statement)
            return None if len(scalar_calls) == 1 else existing
        def execute(self, statement):
            class Result:
                def scalar_one_or_none(self):
                    return SimpleNamespace(status="active", version=1)
            return Result()

    monkeypatch.setattr(service, "SessionLocal", lambda: Session())
    monkeypatch.setattr(service, "_order_dict", lambda order: {"replayed": order is existing})

    result = service.submit_limit_order(
        "paper-account", "client-order-1", "sh600000",
        "buy", 100, "10.00",
    )

    assert result == {"replayed": True}
    assert len(scalar_calls) == 2
    assert scalar_calls[1]._for_update_arg is not None



def test_paper_account_reconciliation_detects_same_day_fill_t_plus_one_violation():
    from ashare.database import PaperFill, PaperOrder, SessionLocal
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, reconcile_paper_account,
        submit_limit_order,
    )

    account_id = create_account("paper-t1-reconcile", "100000")["account_id"]
    submit_limit_order(
        account_id, "t1-reconcile-buy", "sh600000", "buy", 100, "10.00",
    )
    trade_day = date(2026, 12, 20)
    _seed_paper_execution_market(trade_day)
    result = execute_paper_orders_for_day(
        trade_day, bar_source="paper_test_bars",
        limit_source="paper_test_limits", account_id=account_id,
    )
    assert result["orders"][0]["status"] == "filled"

    with SessionLocal() as session, session.begin():
        fill = session.query(PaperFill).filter_by(account_id=account_id).one()
        order = session.get(PaperOrder, fill.order_id)
        assert order is not None
        fill.trade_date = order.created_at.date()

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "fill_violates_t_plus_one"
        for item in report["discrepancies"]
    )


@pytest.mark.parametrize(
    "cash_balance,reserved_cash,expected_code",
    [
        ("-1.0000", "0.0000", "cash_balance_negative"),
        ("100.0000", "-1.0000", "reserved_cash_negative"),
        ("100.0000", "101.0000", "reserved_cash_exceeds_cash_balance"),
    ],
)
def test_paper_reconciliation_detects_impossible_account_cash_invariants(
    cash_balance, reserved_cash, expected_code,
):
    from ashare.database import engine
    from ashare.paper_trading.service import create_account, reconcile_paper_account

    account_id = create_account("paper-cash-invariant", "100000")["account_id"]

    # Simulate out-of-band database corruption while preserving the normal
    # account CHECK constraint for all application writes.
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA ignore_check_constraints=ON")
        connection.commit()
        try:
            with connection.begin():
                connection.exec_driver_sql(
                    "UPDATE paper_accounts SET cash_balance = ?, reserved_cash = ? "
                    "WHERE id = ?",
                    (cash_balance, reserved_cash, account_id),
                )
        finally:
            connection.exec_driver_sql("PRAGMA ignore_check_constraints=OFF")
            connection.commit()

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == expected_code
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_rejects_fully_filled_order_marked_partial():
    from ashare.database import PaperOrder, SessionLocal
    from ashare.paper_trading.service import (
        create_account, execute_paper_orders_for_day, reconcile_paper_account,
        submit_limit_order,
    )

    account_id = create_account("paper-partial-status", "100000")["account_id"]
    submit_limit_order(
        account_id, "partial-status-buy", "sh600000", "buy", 100, "10.00",
    )
    trade_day = date(2026, 12, 20)
    _seed_paper_execution_market(trade_day)
    result = execute_paper_orders_for_day(
        trade_day, bar_source="paper_test_bars",
        limit_source="paper_test_limits", account_id=account_id,
    )
    assert result["orders"][0]["status"] == "filled"

    with SessionLocal() as session, session.begin():
        order = session.query(PaperOrder).filter_by(
            account_id=account_id, client_order_id="partial-status-buy",
        ).one()
        order.status = "partially_filled"

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "partial_status_quantity_mismatch"
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_detects_corrupted_order_status():
    from ashare.database import engine
    from ashare.paper_trading.service import (
        create_account, reconcile_paper_account, submit_limit_order,
    )

    account_id = create_account("paper-invalid-order-status", "100000")["account_id"]
    order = submit_limit_order(
        account_id, "invalid-status-order", "sh600000", "buy", 100, "10.00",
    )
    order_id = order["order_id"]

    # Simulate out-of-band corruption while preserving constraints for normal writes.
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA ignore_check_constraints=ON")
        connection.commit()
        try:
            with connection.begin():
                connection.exec_driver_sql(
                    "UPDATE paper_orders SET status = ?, reserved_amount = 0 WHERE id = ?",
                    ("corrupted", order_id),
                )
                connection.exec_driver_sql(
                    "UPDATE paper_accounts SET reserved_cash = 0 WHERE id = ?",
                    (account_id,),
                )
        finally:
            connection.exec_driver_sql("PRAGMA ignore_check_constraints=OFF")
            connection.commit()

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "order_status_invalid"
        for item in report["discrepancies"]
    )


def test_paper_account_reconciliation_detects_nonpositive_order_quantity():
    from ashare.database import engine
    from ashare.paper_trading.service import (
        create_account, reconcile_paper_account, submit_limit_order,
    )

    account_id = create_account("paper-invalid-order-quantity", "100000")["account_id"]
    order = submit_limit_order(
        account_id, "invalid-quantity-order", "sh600000", "buy", 100, "10.00",
    )
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA ignore_check_constraints=ON")
        connection.commit()
        try:
            with connection.begin():
                connection.exec_driver_sql(
                    "UPDATE paper_orders SET quantity = 0, status = 'cancelled', "
                    "reserved_amount = 0 WHERE id = ?",
                    (order["order_id"],),
                )
                connection.exec_driver_sql(
                    "UPDATE paper_accounts SET reserved_cash = 0 WHERE id = ?",
                    (account_id,),
                )
        finally:
            connection.exec_driver_sql("PRAGMA ignore_check_constraints=OFF")
            connection.commit()

    report = reconcile_paper_account(account_id)
    assert report["status"] == "inconsistent"
    assert any(
        item["code"] == "order_quantity_invalid"
        for item in report["discrepancies"]
    )


def test_promoted_champion_probation_account_only_allows_matching_executor():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope

    class Result:
        def __init__(self, value):
            self.value = value
        def mappings(self): return self
        def one_or_none(self): return self.value
        def scalar_one_or_none(self): return self.value

    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement, params):
            sql = str(statement)
            if "FROM ml_stock_pool_paired_comparison_accounts" in sql:
                return Result(None)
            if "COALESCE(candidate_version_id,0)" in sql:
                return Result(123)
            assert "l.rollout_state='active'" in sql
            assert "l.champion_version_id=b.candidate_version_id" in sql
            assert "promotion_observation_done" in sql
            assert "promoted.action='promoted'" in sql
            return Result(123)

    with pytest.raises(ValueError, match="禁止手动"):
        _assert_rollout_manual_mutation_scope(Session(), "paper-promoted", None)
    _assert_rollout_manual_mutation_scope(Session(), "paper-promoted", 123)
    with pytest.raises(ValueError, match="灰度候选"):
        _assert_rollout_manual_mutation_scope(Session(), "paper-promoted", 124)


def test_paired_comparison_accounts_remain_locked_without_exact_executor_context():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope
    class Result:
        def mappings(self): return self
        def one_or_none(self):
            return {"comparison_run_id":55,"role":"incumbent","model_version_id":90,
                    "owner_id":"owner-1","pool_id":"a"*16,"horizon_days":5}
    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement, params):
            assert "ml_stock_pool_paired_comparison_accounts" in str(statement)
            return Result()
    with pytest.raises(ValueError, match="禁止人工"):
        _assert_rollout_manual_mutation_scope(Session(),"baseline-account",None)


@pytest.mark.parametrize(("role","model_id","expected"),[
    ("candidate",101,True),("incumbent",90,True),("incumbent",91,False),
])
def test_paired_comparison_executor_requires_exact_role_and_model_binding(role,model_id,expected):
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope
    class Result:
        def __init__(self,value): self.value=value
        def mappings(self): return self
        def one_or_none(self): return self.value
    class Session:
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self,statement,params):
            sql=str(statement)
            if "FROM ml_stock_pool_paired_comparison_accounts" in sql:
                return Result({"comparison_run_id":55,"role":role,
                    "model_version_id":90 if role=="incumbent" else 101,
                    "owner_id":"owner-1","pool_id":"a"*16,"horizon_days":5})
            if "FROM ml_stock_pool_paired_comparison_runs" in sql:
                return Result({"owner_id":"owner-1","pool_id":"a"*16,"horizon_days":5,
                    "candidate_version_id":101,"incumbent_version_id":90,"status":"running",
                    "rollout_state":"shadow","lifecycle_candidate_version_id":101,
                    "champion_version_id":90,"previous_version_id":None,"promotion_exists":0,"observation_done":0})
            raise AssertionError(sql)
    args={"paired_comparison_run_id":55,"paired_comparison_role":role,"paired_model_version_id":model_id}
    if expected:
        _assert_rollout_manual_mutation_scope(Session(),"paired-account",None,**args)
    else:
        with pytest.raises(ValueError):
            _assert_rollout_manual_mutation_scope(Session(),"paired-account",None,**args)


def test_paired_comparison_executor_rejects_completed_observation():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope
    class Result:
        def __init__(self,value): self.value=value
        def mappings(self): return self
        def one_or_none(self): return self.value
    class Session:
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self,statement,params):
            if "FROM ml_stock_pool_paired_comparison_accounts" in str(statement):
                return Result({"comparison_run_id":55,"role":"candidate","model_version_id":101,
                    "owner_id":"owner-1","pool_id":"a"*16,"horizon_days":5})
            return Result({"owner_id":"owner-1","pool_id":"a"*16,"horizon_days":5,
                "candidate_version_id":101,"incumbent_version_id":90,"status":"running",
                "rollout_state":"active","lifecycle_candidate_version_id":None,
                "champion_version_id":101,"previous_version_id":90,
                "promotion_exists":1,"observation_done":1})
    with pytest.raises(ValueError,match="生命周期已结束"):
        _assert_rollout_manual_mutation_scope(Session(),"paired-account",None,
            paired_comparison_run_id=55,paired_comparison_role="candidate",paired_model_version_id=101)


def test_paired_order_attribution_requires_exact_run_role_and_model_prefix():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_candidate_order_attribution
    _assert_candidate_order_attribution(
        SimpleNamespace(
            reason="stock-pool-pair:55:incumbent:90; automated baseline",
            model_version_id=90, model_comparison_run_id=55,
            model_comparison_role="incumbent",
        ),
        None,paired_comparison_run_id=55,paired_comparison_role="incumbent",paired_model_version_id=90)
    for reason,version,run_id,role in (
        ("manual order",90,55,"incumbent"),
        ("stock-pool-pair:55:candidate:90; wrong role",90,55,"candidate"),
        ("stock-pool-pair:54:incumbent:90; wrong run",90,54,"incumbent"),
    ):
        with pytest.raises(ValueError,match="结构化归因"):
            _assert_candidate_order_attribution(SimpleNamespace(
                reason=reason, model_version_id=version,
                model_comparison_run_id=run_id, model_comparison_role=role,
            ),None,paired_comparison_run_id=55,paired_comparison_role="incumbent",paired_model_version_id=90)


def test_paired_execution_arguments_cannot_be_partial_or_mixed():
    from ashare.paper_trading.service import _validate_paired_execution_arguments
    with pytest.raises(ValueError,match="完整 run/role/model"):
        _validate_paired_execution_arguments(55,"candidate",None,account_id="a")
    with pytest.raises(ValueError,match="不能混用"):
        _validate_paired_execution_arguments(55,"candidate",101,
            rollout_candidate_version_id=101,account_id="a")


def test_paired_accounts_are_always_excluded_from_global_paper_executor():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _active_shadow_rollout_account_ids
    class Result:
        def scalars(self): return self
        def all(self): return ["paired-candidate", "paired-incumbent"]
    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self, statement):
            sql=str(statement)
            assert "UNION" in sql
            assert "ml_stock_pool_paired_comparison_accounts" in sql
            assert "WHERE r.status" not in sql
            return Result()
    assert _active_shadow_rollout_account_ids(Session()) == {
        "paired-candidate", "paired-incumbent",
    }


def test_paired_executor_can_continue_during_valid_promoted_observation():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope
    class Result:
        def __init__(self,value): self.value=value
        def mappings(self): return self
        def one_or_none(self): return self.value
    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self,statement,params):
            if "FROM ml_stock_pool_paired_comparison_accounts" in str(statement):
                return Result({"comparison_run_id":55,"role":"incumbent","model_version_id":90,
                    "owner_id":"owner-1","pool_id":"a"*16,"horizon_days":5})
            return Result({"owner_id":"owner-1","pool_id":"a"*16,"horizon_days":5,
                "candidate_version_id":101,"incumbent_version_id":90,"status":"running",
                "rollout_state":"active","lifecycle_candidate_version_id":None,
                "champion_version_id":101,"previous_version_id":90,"promotion_exists":1,"observation_done":0})
    _assert_rollout_manual_mutation_scope(
        Session(),"baseline-account",None,paired_comparison_run_id=55,
        paired_comparison_role="incumbent",paired_model_version_id=90,
    )


def test_paired_order_submission_requires_exact_run_role_model_tag():
    from ashare.paper_trading.service import submit_limit_order
    with pytest.raises(ValueError,match="精确 run/role/model 归因标记"):
        submit_limit_order(
            "paired-account","paired-untagged","sh600000","buy",100,"10.00",
            reason="ordinary automated order",
            paired_comparison_run_id=55,paired_comparison_role="candidate",
            paired_model_version_id=101,
        )


def test_paired_execution_requires_complete_context_and_account_scope():
    from datetime import date
    from ashare.paper_trading.service import execute_paper_orders_for_day
    with pytest.raises(ValueError,match="完整 run/role/model"):
        execute_paper_orders_for_day(
            date(2026,12,21),bar_source="baostock",limit_source="baostock",
            account_id="paired-account",paired_comparison_run_id=55,
            paired_comparison_role="candidate",
        )
    with pytest.raises(ValueError,match="专用账户"):
        execute_paper_orders_for_day(
            date(2026,12,21),bar_source="baostock",limit_source="baostock",
            paired_comparison_run_id=55,paired_comparison_role="candidate",
            paired_model_version_id=101,
        )


def test_paired_cancel_scope_rejects_manual_cancellation_and_allows_exact_internal_cleanup():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_paired_cancel_scope
    class Result:
        def __init__(self,value): self.value=value
        def mappings(self): return self
        def one_or_none(self): return self.value
    class Session:
        def __init__(self,binding): self.binding=binding
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self,statement,params):
            return Result(self.binding)
    binding={"comparison_run_id":55,"role":"incumbent","model_version_id":90}
    with pytest.raises(ValueError,match="禁止人工修改订单状态"):
        _assert_paired_cancel_scope(Session(binding),"baseline-account")
    _assert_paired_cancel_scope(
        Session(binding),"baseline-account",paired_comparison_run_id=55,
        paired_comparison_role="incumbent",paired_model_version_id=90,
        allow_ended_cleanup=True,
    )
    with pytest.raises(ValueError,match="身份不匹配"):
        _assert_paired_cancel_scope(
            Session(binding),"baseline-account",paired_comparison_run_id=55,
            paired_comparison_role="candidate",paired_model_version_id=101,
            allow_ended_cleanup=True,
        )


def test_unpaired_sqlite_cancel_scope_remains_available():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_paired_cancel_scope
    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    _assert_paired_cancel_scope(Session(),"ordinary-account")


def test_manual_reject_is_blocked_for_paired_account():
    from types import SimpleNamespace
    from ashare.paper_trading.service import _assert_paired_cancel_scope
    class Result:
        def mappings(self): return self
        def one_or_none(self):
            return {"comparison_run_id":55,"role":"candidate","model_version_id":101}
    class Session:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        def execute(self,statement,params):
            return Result()
    with pytest.raises(ValueError,match="禁止人工修改订单状态"):
        _assert_paired_cancel_scope(Session(),"paired-candidate")


def test_paired_order_execution_query_excludes_orders_created_on_same_trade_date():
    from datetime import date, datetime, time
    from sqlalchemy import select
    from ashare.database import PaperOrder
    from ashare.paper_trading.service import _apply_paired_order_execution_date_filter
    trade_date=date(2026,12,22)
    query=select(PaperOrder).where(PaperOrder.status.in_({"pending","partially_filled"}))
    query=_apply_paired_order_execution_date_filter(
        query,trade_date=trade_date,paired_context=True,
    )
    compiled=str(query.compile(compile_kwargs={"literal_binds":True}))
    assert "created_at <" in compiled
    assert "2026-12-22 00:00:00" in compiled


def test_historical_replay_checks_execution_watermark_before_expiring_orders(monkeypatch):
    from datetime import date
    from ashare.paper_trading import service

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_bind(self):
            from types import SimpleNamespace
            return SimpleNamespace(dialect=SimpleNamespace(name='sqlite'))

        def scalar(self, statement):
            sql = str(statement)
            if "paper_fills" in sql.lower():
                return None
            if "paper_accounts.last_execution_date" in sql.lower():
                return date(2026, 12, 22)
            raise AssertionError(f"unexpected query before expiry: {sql}")

    monkeypatch.setattr(service, "SessionLocal", lambda: Session())
    monkeypatch.setattr(
        service, "expire_paper_orders_for_day",
        lambda *args, **kwargs: pytest.fail("historical replay must be rejected before expiry"),
    )

    with pytest.raises(ValueError, match="执行水位已推进"):
        service.execute_paper_orders_for_day(
            date(2026, 12, 21),
            bar_source="baostock",
            limit_source="baostock",
            account_id="paper-account",
        )



@pytest.mark.parametrize("model_version_id", [2**63, 2**80])
def test_paired_execution_rejects_model_version_outside_mysql_bigint(model_version_id):
    from ashare.paper_trading.service import _validate_paired_execution_arguments

    with pytest.raises(ValueError, match="paired_model_version_id 无效"):
        _validate_paired_execution_arguments(
            55, "candidate", model_version_id, account_id="paired-account",
        )

@pytest.mark.parametrize("candidate_version_id", [2**63, 2**80])
def test_rollout_candidate_execution_rejects_id_outside_mysql_bigint(candidate_version_id):
    from datetime import date
    from ashare.paper_trading.service import execute_paper_orders_for_day

    with pytest.raises(ValueError, match="候选灰度成交必须提供有效候选版本"):
        execute_paper_orders_for_day(
            date(2026, 12, 22),
            bar_source="baostock",
            limit_source="baostock",
            account_id="rollout-account",
            rollout_candidate_version_id=candidate_version_id,
        )


@pytest.mark.parametrize("candidate_version_id", [2**63, 2**80])
def test_rollout_candidate_scope_rejects_id_outside_mysql_bigint(candidate_version_id):
    from ashare.paper_trading.service import _assert_rollout_manual_mutation_scope

    with pytest.raises(ValueError, match="rollout_candidate_version_id 无效"):
        _assert_rollout_manual_mutation_scope(
            None, "rollout-account", candidate_version_id,
        )
