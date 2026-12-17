undefined

@pytest.mark.parametrize("field,value", [
    ("quantity", True),
    ("quantity", 0),
    ("code", 600000),
    ("sell_date", "20260107"),
    ("cost_basis", -1.0),
    ("net_proceeds", float("inf")),
    ("pnl", 999.0),
    ("return", 0.5),
    ("exit_type", "unknown"),
])
def test_portfolio_restore_rejects_corrupt_realized_trade_without_mutation(field, value):
    portfolio = Portfolio(1_000.0)
    before = portfolio.export_state()
    trade = {
        "code": "sh600000",
        "buy_date": "2026-01-05",
        "sell_date": "2026-01-07",
        "quantity": 100,
        "cost_basis": 1_000.0,
        "net_proceeds": 1_100.0,
        "pnl": 100.0,
        "return": 0.1,
        "exit_type": "market_sell",
    }
    trade[field] = value
    state = valid_snapshot() | {"realized_trades": [trade]}

    with pytest.raises(ValueError):
        portfolio.restore_state(state)

    assert portfolio.export_state() == before


def test_portfolio_restore_accepts_valid_market_sell_and_delisting_realized_records():
    portfolio = Portfolio(1_000.0)
    rows = [
        {
            "code": "sh600000", "buy_date": "2026-01-05",
            "sell_date": "2026-01-07", "quantity": 100,
            "cost_basis": 1_000.0, "net_proceeds": 1_100.0,
            "pnl": 100.0, "return": 0.1, "exit_type": "market_sell",
        },
        {
            "code": "sz000001", "buy_date": None,
            "sell_date": "2026-01-07", "quantity": 100,
            "cost_basis": 0.0, "net_proceeds": 0.0,
            "pnl": 0.0, "return": None,
            "exit_type": "delisting_cash_settlement",
        },
    ]

    portfolio.restore_state(valid_snapshot() | {"realized_trades": rows})

    assert portfolio.realized_trades == rows
