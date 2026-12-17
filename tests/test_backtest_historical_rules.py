from datetime import date

import pandas as pd
import pytest

from ashare.backtest.historical_rules import (
    load_historical_limit_rules,
    load_historical_price_limits,
    resolve_historical_price_limit,
)
from ashare.backtest.models import BacktestError


def _rule(**overrides):
    row = {
        "board": "主板",
        "effective_from": "2020-01-01",
        "effective_to": "2030-12-31",
        "is_st": "*",
        "limit_rate": 0.10,
        "no_limit_listing_sessions": 0,
    }
    row.update(overrides)
    return row


def test_historical_limit_rule_resolves_wildcard_and_st_specific_precedence(tmp_path):
    path = tmp_path / "rules.csv"
    pd.DataFrame([
        _rule(),
        _rule(is_st="true", limit_rate=0.05),
    ]).to_csv(path, index=False)
    rules = load_historical_limit_rules(
        path, date(2026, 1, 1), date(2026, 12, 31)
    )

    normal = resolve_historical_price_limit(
        code="sh600000", trade_date=date(2026, 6, 1),
        previous_close=10, board="主板", is_st=False,
        listing_trading_days=1000, db_upper=None, db_lower=None,
        price_limit_data=None, limit_rule_data=rules,
    )
    st = resolve_historical_price_limit(
        code="sh600001", trade_date=date(2026, 6, 1),
        previous_close=10, board="主板", is_st=True,
        listing_trading_days=1000, db_upper=None, db_lower=None,
        price_limit_data=None, limit_rule_data=rules,
    )

    assert normal.verified and normal.upper == 11.0 and normal.lower == 9.0
    assert st.verified and st.upper == 10.5 and st.lower == 9.5


def test_historical_limit_rule_missing_coverage_fails_closed(tmp_path):
    path = tmp_path / "rules.csv"
    pd.DataFrame([_rule(board="创业板")]).to_csv(path, index=False)
    rules = load_historical_limit_rules(
        path, date(2026, 1, 1), date(2026, 12, 31)
    )

    result = resolve_historical_price_limit(
        code="sh600000", trade_date=date(2026, 6, 1),
        previous_close=10, board="主板", is_st=False,
        listing_trading_days=1000, db_upper=None, db_lower=None,
        price_limit_data=None, limit_rule_data=rules,
    )

    assert not result.verified
    assert result.upper is None and result.lower is None


def test_historical_limit_rule_rejects_overlapping_effective_periods(tmp_path):
    path = tmp_path / "rules.csv"
    pd.DataFrame([
        _rule(effective_from="2020-01-01", effective_to="2026-06-30"),
        _rule(effective_from="2026-06-30", effective_to="2030-12-31"),
    ]).to_csv(path, index=False)

    with pytest.raises(BacktestError, match="区间重叠"):
        load_historical_limit_rules(
            path, date(2026, 1, 1), date(2026, 12, 31)
        )


def test_historical_limit_rule_no_limit_ipo_window_requires_listing_age(tmp_path):
    path = tmp_path / "rules.csv"
    pd.DataFrame([_rule(no_limit_listing_sessions=5)]).to_csv(path, index=False)
    rules = load_historical_limit_rules(
        path, date(2026, 1, 1), date(2026, 12, 31)
    )

    unknown_age = resolve_historical_price_limit(
        code="sh600000", trade_date=date(2026, 6, 1),
        previous_close=10, board="主板", is_st=False,
        listing_trading_days=None, db_upper=None, db_lower=None,
        price_limit_data=None, limit_rule_data=rules,
    )
    ipo_window = resolve_historical_price_limit(
        code="sh600000", trade_date=date(2026, 6, 1),
        previous_close=10, board="主板", is_st=False,
        listing_trading_days=3, db_upper=None, db_lower=None,
        price_limit_data=None, limit_rule_data=rules,
    )

    assert not unknown_age.verified
    assert ipo_window.verified
    assert ipo_window.upper is None and ipo_window.lower is None


def test_exact_daily_price_limit_overrides_rule_table(tmp_path):
    path = tmp_path / "limits.csv"
    pd.DataFrame([{
        "code": "sh600000",
        "trade_date": "2026-06-01",
        "upper_limit": 12.34,
        "lower_limit": 8.76,
    }]).to_csv(path, index=False)
    limits = load_historical_price_limits(
        path, ["sh600000"], date(2026, 1, 1), date(2026, 12, 31)
    )
    result = resolve_historical_price_limit(
        code="sh600000", trade_date=date(2026, 6, 1),
        previous_close=10, board="主板", is_st=False,
        listing_trading_days=1000, db_upper=11, db_lower=9,
        price_limit_data={
            (row.code, row.trade_date.date()): (row.upper_limit, row.lower_limit)
            for row in limits.itertuples(index=False)
        },
        limit_rule_data=pd.DataFrame([_rule()]).assign(
            board="主板",
            effective_from=pd.to_datetime("2020-01-01"),
            effective_to=pd.to_datetime("2030-12-31"),
            is_st=None,
        ),
    )

    assert result.verified
    assert result.upper == 12.34 and result.lower == 8.76
