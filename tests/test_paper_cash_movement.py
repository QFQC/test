from decimal import Decimal

from ashare.paper_trading.service import _money


def test_cash_amount_is_quantized_to_four_decimal_places():
    assert _money("12.34567") == Decimal("12.3457")


def test_cash_amount_rejects_boolean_and_non_finite_values():
    import pytest

    with pytest.raises(ValueError):
        _money(True)
    with pytest.raises(ValueError):
        _money("NaN")
    with pytest.raises(ValueError):
        _money("Infinity")
