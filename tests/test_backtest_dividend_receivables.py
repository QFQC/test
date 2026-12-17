from datetime import date, datetime

import pytest

from ashare.backtest.portfolio import Portfolio
from ashare.backtest.models import BacktestError, Position
from ashare.backtest.checkpoint import _assert_positions, _assert_receivables
from ashare.backtest.multi_strategy import StrategySleeveLedger, build_strategy_equity_summary


def test_engine_checkpoint_serializes_sets_deterministically():
    from ashare.backtest.checkpoint import fingerprint_payload

    first = fingerprint_payload({"symbols": {"sh600000", "sz000001", "bj430047"}})
    second = fingerprint_payload({"symbols": {"bj430047", "sh600000", "sz000001"}})
    assert first == second


def test_portfolio_dividend_receivable_preserves_equity_until_cash_payment():
    portfolio = Portfolio(1000)
    portfolio.accrue_cash_dividend(
        "div-001", "sh600000", 100, 0.5, 0.1, date(2026, 12, 18)
    )

    accrued = portfolio.mark_to_market({}, trade_date=date(2026, 12, 15))
    assert accrued["cash"] == 1000
    assert accrued["dividend_receivables"] == pytest.approx(45)
    assert accrued["equity"] == pytest.approx(1045)

    paid = portfolio.settle_cash_dividend("div-001", date(2026, 12, 18))
    settled = portfolio.mark_to_market({}, trade_date=date(2026, 12, 18))
    assert paid == pytest.approx(45)
    assert settled["cash"] == pytest.approx(1045)
    assert settled["dividend_receivables"] == 0
    assert settled["equity"] == pytest.approx(1045)


def test_portfolio_rejects_early_duplicate_and_unknown_dividend_settlement():
    portfolio = Portfolio(1000)
    portfolio.accrue_cash_dividend(
        "div-001", "sh600000", 100, 0.5, 0, date(2026, 12, 18)
    )

    with pytest.raises(ValueError, match="不得重复"):
        portfolio.accrue_cash_dividend(
            "div-001", "sh600000", 100, 0.5, 0, date(2026, 12, 18)
        )
    with pytest.raises(ValueError, match="尚未到派息日"):
        portfolio.settle_cash_dividend("div-001", date(2026, 12, 17))
    with pytest.raises(ValueError, match="找不到"):
        portfolio.settle_cash_dividend("missing", date(2026, 12, 18))


def test_portfolio_checkpoint_roundtrip_preserves_dividend_receivables():
    portfolio = Portfolio(1000)
    portfolio.accrue_cash_dividend(
        "div-001", "sh600000", 100, 0.5, 0.1, date(2026, 12, 18)
    )

    restored = Portfolio(1)
    restored.restore_state(portfolio.export_state())

    assert restored.total_dividend_receivables == pytest.approx(45)
    assert restored.settle_cash_dividend("div-001", date(2026, 12, 18)) == pytest.approx(45)


def test_legacy_portfolio_checkpoint_defaults_to_no_receivables():
    restored = Portfolio(1)
    restored.restore_state({
        "schema_version": 1,
        "initial_cash": 1000,
        "cash": 1000,
        "positions": [],
        "realized_trades": [],
    })
    assert restored.total_dividend_receivables == 0


def test_multi_strategy_receivables_reconcile_and_settle_by_record_date_weights():
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 0.6, "beta": 0.4}
    )
    allocations = ledger.register_cash_receivable("div-001", 100, {"alpha": 60, "beta": 40}, date(2026, 12, 18))
    assert allocations == pytest.approx({"alpha": 60, "beta": 40})
    assert ledger.total_dividend_receivables() == pytest.approx(100)

    rows = ledger.equity_snapshot({}, date(2026, 12, 15))
    by_name = {row["strategy_name"]: row for row in rows}
    assert by_name["alpha"]["dividend_receivables"] == pytest.approx(60)
    assert by_name["beta"]["dividend_receivables"] == pytest.approx(40)
    assert sum(row["equity"] for row in rows) == pytest.approx(1100)

    assert ledger.settle_cash_receivable("div-001", date(2026, 12, 18)) == pytest.approx(100)
    assert ledger.total_dividend_receivables() == 0
    assert sum(ledger.cash_by_strategy.values()) == pytest.approx(1100)


def test_multi_strategy_checkpoint_preserves_unpaid_receivables():
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 0.6, "beta": 0.4}
    )
    ledger.register_cash_receivable("div-001", 100, {"alpha": 60, "beta": 40}, date(2026, 12, 18))

    restored = StrategySleeveLedger()
    restored.restore_state(ledger.export_state())

    assert restored.total_dividend_receivables() == pytest.approx(100)
    assert restored.settle_cash_receivable(
        "div-001", date(2026, 12, 18)
    ) == pytest.approx(100)


def test_dividend_receivables_reject_datetime_and_preserve_state():
    portfolio = Portfolio(1000)
    with pytest.raises(ValueError, match="纯日期"):
        portfolio.accrue_cash_dividend(
            "div-datetime", "sh600000", 100, 0.5, 0, datetime(2026, 12, 18)
        )

    portfolio.accrue_cash_dividend(
        "div-date", "sh600000", 100, 0.5, 0, date(2026, 12, 18)
    )
    with pytest.raises(ValueError, match="纯日期"):
        portfolio.settle_cash_dividend(
            "div-date", datetime(2026, 12, 18)
        )
    assert portfolio.total_dividend_receivables == pytest.approx(50)
    assert portfolio.settle_cash_dividend(
        "div-date", date(2026, 12, 18)
    ) == pytest.approx(50)


def test_sleeve_receivable_invalid_settlement_date_does_not_consume_receivable():
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 0.6, "beta": 0.4}
    )
    ledger.register_cash_receivable("div-date", 100, {"alpha": 60, "beta": 40}, date(2026, 12, 18))

    with pytest.raises(ValueError, match="纯日期"):
        ledger.settle_cash_receivable(
            "div-date", datetime(2026, 12, 18)
        )

    assert ledger.total_dividend_receivables() == pytest.approx(100)
    assert ledger.settle_cash_receivable(
        "div-date", date(2026, 12, 18)
    ) == pytest.approx(100)



def test_checkpoint_reconciliation_includes_pending_bonus_shares():
    portfolio = Portfolio(2000)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10, last_price=10, market_value=1200,
        pending_bonus_quantity=20,
    )
    ledger = StrategySleeveLedger(
        initial_cash=2000, strategy_weights={"alpha": 1.0}
    )
    ledger.register_buy_fill(
        "sh600000", 120, 1200, {"alpha": 1.0}, date(2026, 12, 14)
    )
    ledger.reconcile_position(
        "sh600000", 120, 1200, date(2026, 12, 15),
        "bonus_shares_ex_date", sellable_quantity=100,
    )

    _assert_positions(portfolio, ledger)



def test_checkpoint_reconciliation_checks_dividend_receivables():
    portfolio = Portfolio(1000)
    portfolio.accrue_cash_dividend(
        "div-001", "sh600000", 100, 0.5, 0.1, date(2026, 12, 18)
    )
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 1.0}
    )
    ledger.register_cash_receivable("div-001", 45, {"alpha": 100}, date(2026, 12, 18))

    _assert_receivables(portfolio, ledger)

    mismatched = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 1.0}
    )
    mismatched.register_cash_receivable("div-001", 44, {"alpha": 100}, date(2026, 12, 18))
    with pytest.raises(BacktestError, match="股利应收账本不一致"):
        _assert_receivables(portfolio, mismatched)



def test_strategy_equity_summary_reports_ending_dividend_receivables():
    summary = build_strategy_equity_summary(
        [{
            "trade_date": "2026-12-18", "strategy_name": "alpha",
            "cash": 500, "market_value": 400,
            "dividend_receivables": 100, "equity": 1000,
        }],
        {"alpha": 900},
    )

    assert summary[0]["final_equity"] == 1000
    assert summary[0]["final_dividend_receivables"] == 100


def test_sleeve_receivable_rejects_early_payment_and_preserves_ledger():
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 0.6, "beta": 0.4}
    )
    ledger.register_cash_receivable(
        "div-early", 100, {"alpha": 60, "beta": 40}, date(2026, 12, 20)
    )

    with pytest.raises(BacktestError, match="尚未到派息日"):
        ledger.settle_cash_receivable("div-early", date(2026, 12, 19))

    assert ledger.total_dividend_receivables() == pytest.approx(100)
    assert ledger.dividend_receivables_by_event["div-early"] == pytest.approx(
        {"alpha": 60, "beta": 40}
    )
    assert ledger.cash_by_strategy == pytest.approx({"alpha": 600, "beta": 400})

    assert ledger.settle_cash_receivable(
        "div-early", date(2026, 12, 20)
    ) == pytest.approx(100)


def test_sleeve_receivable_checkpoint_preserves_pay_date_and_rejects_early_settlement():
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 1.0}
    )
    ledger.register_cash_receivable(
        "div-checkpoint", 50, {"alpha": 100}, date(2026, 12, 22)
    )
    restored = StrategySleeveLedger()
    restored.restore_state(ledger.export_state())

    with pytest.raises(BacktestError, match="尚未到派息日"):
        restored.settle_cash_receivable(
            "div-checkpoint", date(2026, 12, 21)
        )
    assert restored.total_dividend_receivables() == pytest.approx(50)
    assert restored.settle_cash_receivable(
        "div-checkpoint", date(2026, 12, 22)
    ) == pytest.approx(50)


def test_sleeve_checkpoint_rejects_receivable_without_pay_date():
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 1.0}
    )
    ledger.register_cash_receivable(
        "div-legacy", 50, {"alpha": 100}, date(2026, 12, 22)
    )
    state = ledger.export_state()
    state.pop("dividend_receivable_pay_dates")

    with pytest.raises(BacktestError, match="派息日期账本不一致"):
        StrategySleeveLedger().restore_state(state)



def test_sleeve_receivable_rejects_invalid_pay_date():
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 1.0}
    )
    with pytest.raises(ValueError, match="纯日期"):
        ledger.register_cash_receivable(
            "div-invalid-date", 50, {"alpha": 100},
            datetime(2026, 12, 22),
        )
    assert ledger.total_dividend_receivables() == 0


def test_checkpoint_reconciliation_checks_dividend_pay_dates():
    portfolio = Portfolio(1000)
    portfolio.accrue_cash_dividend(
        "div-date-match", "sh600000", 100, 0.5, 0.1, date(2026, 12, 18)
    )
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 1.0}
    )
    ledger.register_cash_receivable(
        "div-date-match", 45, {"alpha": 100}, date(2026, 12, 19)
    )

    with pytest.raises(BacktestError, match="派息日期账本不一致"):
        _assert_receivables(portfolio, ledger)



def test_checkpoint_reconciliation_checks_receivable_amounts_per_event():
    portfolio = Portfolio(1000)
    portfolio.accrue_cash_dividend(
        "div-a", "sh600000", 100, 0.4, 0, date(2026, 12, 18)
    )
    portfolio.accrue_cash_dividend(
        "div-b", "sh600001", 100, 0.5, 0, date(2026, 12, 19)
    )
    ledger = StrategySleeveLedger(
        initial_cash=1000, strategy_weights={"alpha": 1.0}
    )
    # Aggregate totals match (90), but the amounts are assigned to the wrong events.
    ledger.register_cash_receivable(
        "div-a", 50, {"alpha": 100}, date(2026, 12, 18)
    )
    ledger.register_cash_receivable(
        "div-b", 40, {"alpha": 100}, date(2026, 12, 19)
    )

    with pytest.raises(BacktestError, match="事件金额不一致"):
        _assert_receivables(portfolio, ledger)
