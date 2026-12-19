from datetime import date, datetime
from decimal import Decimal

import pytest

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
        _order(), _bar(open="10.10", low="10.05"), date(2026, 12, 19)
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
        _order(), _bar(open="10.90", high="10.90", low="10.90"),
        date(2026, 12, 19),
    ) is None
    assert evaluate_daily_limit_fill(
        _order(side="sell", limit="8.90"),
        _bar(open="8.90", high="8.90", low="8.90"),
        date(2026, 12, 19),
    ) is None
