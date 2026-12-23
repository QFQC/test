from datetime import date

import pandas as pd
import pytest

from ashare.backtest.models import BacktestError, Order, Position
from ashare.backtest.portfolio import Portfolio
from ashare.backtest.market_events import load_corporate_actions, resolve_share_ex_date


def test_bonus_shares_are_valued_on_ex_date_but_not_sellable_until_credit():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )

    shares = portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )
    position = portfolio.positions["sh600000"]

    assert shares == 50
    assert position.quantity == 100
    assert position.pending_bonus_quantity == 50
    assert position.sellable_quantity == 100
    assert position.average_cost == pytest.approx(10.0 / 1.5)
    assert position.last_price == pytest.approx(10.0 / 1.5)
    assert position.market_value == pytest.approx(1_000.0)

    portfolio.roll_trade_day()
    assert position.sellable_quantity == 100

    valuation = portfolio.mark_to_market({"sh600000": 6.8}, date(2025, 1, 6))
    assert valuation["market_value"] == pytest.approx(1_020.0)

    assert portfolio.credit_bonus_shares("sh600000", 50, date(2025, 1, 10)) == 50
    assert position.quantity == 150
    assert position.pending_bonus_quantity == 0
    assert position.sellable_quantity == 150
    assert position.market_value == pytest.approx(1_020.0)


def test_pending_bonus_entitlement_survives_portfolio_checkpoint_round_trip():
    portfolio = Portfolio(10_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )

    restored = Portfolio(1.0)
    restored.restore_state(portfolio.export_state())
    position = restored.positions["sh600000"]

    assert position.quantity == 100
    assert position.pending_bonus_quantity == 50
    assert position.sellable_quantity == 100


def test_bonus_credit_rejects_duplicate_or_excess_credit():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )
    with pytest.raises(ValueError, match="待到账"):
        portfolio.credit_bonus_shares("sh600000", 51, date(2025, 1, 10))


def test_share_ex_date_can_be_inferred_from_next_trading_session():
    event = pd.Series({
        "record_date": pd.Timestamp("2025-01-03"),
        "share_ex_date": pd.NaT,
    })
    assert resolve_share_ex_date(
        event, [date(2025, 1, 3), date(2025, 1, 6), date(2025, 1, 7)]
    ) == date(2025, 1, 6)


def test_corporate_action_loader_rejects_invalid_explicit_share_ex_date(tmp_path):
    path = tmp_path / "actions.csv"
    pd.DataFrame([{
        "code": "sh600000",
        "record_date": "2025-01-03",
        "cash_pay_date": "",
        "share_credit_date": "2025-01-10",
        "share_ex_date": "not-a-date",
        "cash_per_share": 0,
        "share_ratio": 0.5,
    }]).to_csv(path, index=False)

    with pytest.raises(BacktestError, match="share_ex_date"):
        load_corporate_actions(
            path, ["sh600000"], date(2025, 1, 1), date(2025, 1, 31)
        )


def test_split_adjustment_preserves_pending_bonus_entitlements():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )

    adjusted = portfolio.apply_share_ratio_adjustment(
        "sh600000", 2.0, date(2025, 1, 6)
    )
    position = portfolio.positions["sh600000"]

    assert adjusted["new_pending_bonus_quantity"] == 100
    assert position.quantity == 200
    assert position.pending_bonus_quantity == 100
    assert position.sellable_quantity == 200
    assert position.market_value == pytest.approx(1_000.0)


def test_delisting_cash_settlement_includes_pending_bonus_entitlement():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )

    result = portfolio.apply_delisting_cash_settlement(
        "sh600000", 5.0, date(2025, 1, 10)
    )

    assert result["quantity"] == 150
    assert result["cash_proceeds"] == pytest.approx(750.0)
    assert "sh600000" not in portfolio.positions
    assert portfolio.cash == pytest.approx(1_750.0)


def test_pending_bonus_reconciliation_matches_multi_strategy_physical_account():
    from ashare.backtest.engine import _assert_multi_strategy_reconciliation
    from ashare.backtest.multi_strategy import StrategySleeveLedger

    day = date(2025, 1, 3)
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    ledger = StrategySleeveLedger(1_000.0, {"strategy_a": 1.0})
    ledger.register_buy_fill("sh600000", 100, 1_000.0, {"strategy_a": 1.0}, day)

    portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, day, sellable=False
    )
    position = portfolio.positions["sh600000"]
    economic_quantity = position.quantity + position.pending_bonus_quantity
    ledger.reconcile_position(
        "sh600000", economic_quantity,
        position.average_cost * economic_quantity,
        day, "bonus_ex_date", sellable_quantity=position.sellable_quantity,
    )

    _assert_multi_strategy_reconciliation(portfolio, ledger, day)

    ledger.roll_trade_day()
    ledger.reconcile_position(
        "sh600000", economic_quantity,
        position.average_cost * economic_quantity,
        date(2025, 1, 6), "next_day_t1",
        sellable_quantity=position.sellable_quantity,
    )
    _assert_multi_strategy_reconciliation(portfolio, ledger, date(2025, 1, 6))


def test_pending_sell_orders_expand_when_bonus_shares_become_tradable():
    from types import SimpleNamespace
    from ashare.backtest.engine import _resize_pending_sell_orders_after_bonus

    position = SimpleNamespace(sellable_quantity=150)
    order = Order(
        order_id=1, code="sh600000", side="sell",
        signal_date=date(2025, 1, 2), execute_date=date(2025, 1, 3),
        quantity=100, filled_quantity=20,
    )

    assert _resize_pending_sell_orders_after_bonus(
        [order], "sh600000", position
    ) == 1
    assert order.quantity == 170
    assert order.remaining_quantity == 150


def test_engine_books_bonus_shares_on_ex_date_and_unlocks_on_credit(monkeypatch):
    from types import SimpleNamespace

    import ashare.backtest.engine as engine
    from ashare.backtest.models import BacktestConfig

    dates = [
        date(2025, 1, 1), date(2025, 1, 2), date(2025, 1, 3),
        date(2025, 1, 6), date(2025, 1, 7), date(2025, 1, 10),
        date(2025, 1, 15),
    ]
    prices = [10.0, 10.0, 6.67, 6.8, 6.18, 6.2, 6.2]
    bars = pd.DataFrame([
        {
            "code": "sh600000",
            "trade_date": pd.Timestamp(day),
            "open": price, "high": price + 0.05, "low": price - 0.05,
            "close": price, "volume": 100_000, "tradestatus": 1,
            "upper_limit": None, "lower_limit": None,
        }
        for day, price in zip(dates, prices)
    ])
    actions = pd.DataFrame([
        {
            "code": "sh600000", "record_date": pd.Timestamp("2025-01-02"),
            "cash_ex_date": pd.NaT, "cash_pay_date": pd.NaT,
            "share_credit_date": pd.Timestamp("2025-01-10"),
            "share_ex_date": pd.Timestamp("2025-01-03"),
            "cash_per_share": 0.0, "cash_tax_rate": 0.0, "share_ratio": 0.5,
            "rights_ratio": 0.0, "rights_price": 0.0, "rights_pay_date": pd.NaT,
            "rights_credit_date": pd.NaT, "rights_subscribe": False, "split_ratio": 1.0,
            "split_effective_date": pd.NaT, "event_id": "bonus-2025-01-a",
        },
        {
            "code": "sh600000", "record_date": pd.Timestamp("2025-01-06"),
            "cash_ex_date": pd.NaT, "cash_pay_date": pd.NaT,
            "share_credit_date": pd.Timestamp("2025-01-15"),
            "share_ex_date": pd.Timestamp("2025-01-07"),
            "cash_per_share": 0.0, "cash_tax_rate": 0.0, "share_ratio": 0.1,
            "rights_ratio": 0.0, "rights_price": 0.0, "rights_pay_date": pd.NaT,
            "rights_credit_date": pd.NaT, "rights_subscribe": False, "split_ratio": 1.0,
            "split_effective_date": pd.NaT, "event_id": "bonus-2025-01-b",
        },
    ])

    monkeypatch.setattr(engine, "_capture_external_csv_inputs", lambda config, **kwargs: ({}, {}))
    def load_quality_approved_bars(*args, **kwargs):
        result = bars.copy()
        result.attrs["data_quality_evidence"] = {"status": "passed"}
        return result

    monkeypatch.setattr(engine, "load_backtest_data", load_quality_approved_bars)
    monkeypatch.setattr(engine, "load_calendar", lambda *args, **kwargs: dates)
    monkeypatch.setattr(
        engine, "load_stock_metadata",
        lambda codes: {"sh600000": {"listing_date": "2020-01-01"}},
    )
    monkeypatch.setattr(engine, "load_security_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, "load_corporate_actions", lambda *args, **kwargs: actions.copy())
    monkeypatch.setattr(engine, "load_delisting_settlements", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, "load_security_reorganizations", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, "load_historical_price_limits", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, "load_historical_limit_rules", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, "load_industry_map", lambda *args, **kwargs: None)

    def fake_strategy(name, context, *, params, apply_risk_filter):
        if context.signal_date == dates[0]:
            signals = [SimpleNamespace(
                code="sh600000", action="buy", target_weight=0.1, metadata={},
                signal_date=dates[0], execute_date=dates[1], reason="test entry",
            )]
        else:
            signals = []
        return SimpleNamespace(signals=signals)

    monkeypatch.setattr(engine, "run_strategy", fake_strategy)

    config = BacktestConfig(
        start_date=dates[0], end_date=dates[-1], strategy_name="test_strategy",
        initial_cash=10_000.0, signal_adjust_type="none", execution_adjust_type="none",
        allow_unverified_limit_fill=True, min_listing_days=0,
        commission_rate=0.0, min_commission=0.0, stamp_duty_rate=0.0,
        transfer_fee_rate=0.0, slippage_rate=0.0, max_participation_rate=1.0,
        max_position=1.0, max_single_weight=0.1,
        stop_loss_pct=None, take_profit_pct=None, trailing_stop_pct=None,
        corporate_actions_path=None,
    )

    result = engine.run_backtest(config)
    ex_day_a = next(row for row in result.daily_positions if row["trade_date"] == "2025-01-03")
    ex_day_b = next(row for row in result.daily_positions if row["trade_date"] == "2025-01-07")
    credit_day_a = next(row for row in result.daily_positions if row["trade_date"] == "2025-01-10")
    credit_day_b = next(row for row in result.daily_positions if row["trade_date"] == "2025-01-15")

    assert ex_day_a["quantity"] == 100
    assert ex_day_a["pending_bonus_quantity"] == 50
    assert ex_day_a["sellable_quantity"] == 100

    # The second record date includes the first action's pending economic shares.
    assert ex_day_b["quantity"] == 100
    assert ex_day_b["pending_bonus_quantity"] == 65
    assert ex_day_b["sellable_quantity"] == 100

    assert credit_day_a["quantity"] == 150
    assert credit_day_a["pending_bonus_quantity"] == 15
    assert credit_day_a["sellable_quantity"] == 150

    assert credit_day_b["quantity"] == 165
    assert credit_day_b["pending_bonus_quantity"] == 0
    assert credit_day_b["sellable_quantity"] == 165



def test_share_exchange_rejects_source_with_pending_bonus_without_mutation():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.apply_bonus_shares(
        "sh600000", 100, 0.5, date(2025, 1, 3), sellable=False
    )
    before = portfolio.export_state()
    with pytest.raises(ValueError, match="尚未到账"):
        portfolio.apply_share_exchange(
            "sh600000", "sh600001", 1.0, 0.0, date(2025, 1, 6)
        )
    assert portfolio.export_state() == before


def test_share_exchange_preserves_target_pending_bonus_valuation():
    portfolio = Portfolio(1_000.0)
    portfolio.positions["sh600000"] = Position(
        code="sh600000", quantity=100, sellable_quantity=100,
        average_cost=10.0, last_price=10.0, market_value=1_000.0,
    )
    portfolio.positions["sh600001"] = Position(
        code="sh600001", quantity=50, sellable_quantity=50,
        pending_bonus_quantity=10, average_cost=8.0, last_price=8.0,
        market_value=480.0,
    )
    result = portfolio.apply_share_exchange(
        "sh600000", "sh600001", 1.0, 0.0, date(2025, 1, 6)
    )
    target = portfolio.positions["sh600001"]
    assert result["target_quantity"] == 100
    assert target.quantity == 150
    assert target.pending_bonus_quantity == 10
    assert target.sellable_quantity == 150
    assert target.average_cost == pytest.approx((60 * 8.0 + 100 * 10.0) / 160)
    assert target.market_value == pytest.approx(160 * 8.0)
