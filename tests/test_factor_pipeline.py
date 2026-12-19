from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from ashare.analysis.factor_normalizer import (
    cross_sectional_normalize,
    industry_neutralize,
)
from ashare.analysis.factor_service import calculate_factors


def test_cross_sectional_normalization_is_grouped_by_trade_date():
    frame = pd.DataFrame({
        "trade_date": [
            date(2026, 12, 15), date(2026, 12, 15), date(2026, 12, 15),
            date(2026, 12, 16), date(2026, 12, 16), date(2026, 12, 16),
        ],
        "factor": [1.0, 2.0, 3.0, 10.0, 20.0, 30.0],
    })
    result = cross_sectional_normalize(
        frame,
        factor_columns=["factor"],
        method="zscore",
    )
    for _, group in result.groupby("trade_date"):
        assert group["factor"].mean() == pytest.approx(0.0)
        assert group["factor"].std(ddof=0) == pytest.approx(1.0)


def test_industry_neutralization_preserves_missing_industry_as_nan():
    frame = pd.DataFrame({
        "trade_date": [date(2026, 12, 16)] * 3,
        "industry": ["bank", "bank", None],
        "factor": [1.0, 3.0, 100.0],
    })
    result = industry_neutralize(
        frame,
        factor_columns=["factor"],
        standardize=False,
    )
    assert result.loc[0, "factor"] == pytest.approx(-1.0)
    assert result.loc[1, "factor"] == pytest.approx(1.0)
    assert np.isnan(result.loc[2, "factor"])


def test_fundamental_factor_rejects_publication_after_factor_date():
    frame = pd.DataFrame({
        "code": ["sh600000"],
        "trade_date": [date(2026, 12, 15)],
        "report_publish_date": [date(2026, 12, 16)],
        "roe": [12.5],
    })
    with pytest.raises(ValueError, match="未来函数风险"):
        calculate_factors(frame, factors=["roe"], normalize=False)


def test_fundamental_factor_accepts_previously_published_report():
    frame = pd.DataFrame({
        "code": ["sh600000"],
        "trade_date": [date(2026, 12, 16)],
        "report_publish_date": [date(2026, 12, 15)],
        "roe": [12.5],
    })
    result = calculate_factors(frame, factors=["roe"], normalize=False)
    assert result.loc[0, "roe"] == pytest.approx(12.5)
    assert result.loc[0, "roe_raw"] == pytest.approx(12.5)


def test_indicator_calculation_groups_by_code_and_restores_input_order():
    from ashare.analysis.indicator_service import calculate_indicators

    frame = pd.DataFrame([
        {"code": "A", "trade_date": date(2026, 12, 16), "open": 2, "high": 2, "low": 2, "close": 2, "volume": 100},
        {"code": "B", "trade_date": date(2026, 12, 15), "open": 10, "high": 10, "low": 10, "close": 10, "volume": 100},
        {"code": "A", "trade_date": date(2026, 12, 15), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 100},
        {"code": "B", "trade_date": date(2026, 12, 16), "open": 20, "high": 20, "low": 20, "close": 20, "volume": 100},
    ])
    result = calculate_indicators(
        frame,
        indicators=["ma"],
        params={"ma": {"periods": (2,)}},
    )
    assert result["code"].tolist() == ["A", "B", "A", "B"]
    assert result.loc[0, "ma_2"] == pytest.approx(1.5)
    assert pd.isna(result.loc[1, "ma_2"])
    assert pd.isna(result.loc[2, "ma_2"])
    assert result.loc[3, "ma_2"] == pytest.approx(15.0)


def test_multiple_fundamental_factors_preserve_raw_values():
    frame = pd.DataFrame({
        "code": ["A", "B"],
        "trade_date": [date(2026, 12, 16)] * 2,
        "report_publish_date": [date(2026, 12, 15)] * 2,
        "roe": [10.0, 20.0],
        "profit_growth": [5.0, 15.0],
    })
    result = calculate_factors(
        frame,
        factors=["roe", "profit_growth"],
        normalize=False,
    )
    assert result["roe"].tolist() == [10.0, 20.0]
    assert result["roe_raw"].tolist() == [10.0, 20.0]
    assert result["profit_growth"].tolist() == [5.0, 15.0]
    assert result["profit_growth_raw"].tolist() == [5.0, 15.0]

def test_fundamental_factor_rejects_same_day_publication_without_timestamp():
    frame = pd.DataFrame({
        "code": ["sh600000"],
        "trade_date": [date(2026, 12, 16)],
        "report_publish_date": [date(2026, 12, 16)],
        "roe": [12.5],
    })
    with pytest.raises(ValueError, match="无法确认收盘前可用"):
        calculate_factors(frame, factors=["roe"], normalize=False)


def test_backtest_factor_loader_rejects_same_day_fundamental_publication(tmp_path):
    from ashare.backtest.engine import _load_factor_data
    from ashare.backtest.models import BacktestError

    path = tmp_path / "factors.csv"
    pd.DataFrame({
        "code": ["sh600000"],
        "trade_date": ["2026-12-16"],
        "report_publish_date": ["2026-12-16"],
        "roe": [12.5],
    }).to_csv(path, index=False)

    with pytest.raises(BacktestError, match="无法确认收盘前可用"):
        _load_factor_data(
            path, ["sh600000"], date(2026, 12, 16),
            date(2026, 12, 16), "mid_fundamental_trend",
        )




@pytest.mark.parametrize("bad_code", ["", "   ", None, 600000])
def test_factor_input_rejects_empty_or_non_string_security_codes(bad_code):
    frame = pd.DataFrame({
        "code": [bad_code],
        "trade_date": [date(2026, 12, 16)],
        "close": [10.0],
    })
    with pytest.raises(ValueError, match="code"):
        calculate_factors(frame, factors=["momentum_20"], normalize=False)


@pytest.mark.parametrize("bad_date", [20261216, 0, True])
def test_factor_input_rejects_numeric_trade_dates(bad_date):
    frame = pd.DataFrame({
        "code": ["sh600000"],
        "trade_date": [bad_date],
        "close": [10.0],
    })
    with pytest.raises(ValueError, match="trade_date"):
        calculate_factors(frame, factors=["momentum_20"], normalize=False)



@pytest.mark.parametrize("bad_publication_date", [20261216, 0, True])
def test_fundamental_factor_rejects_numeric_publication_dates(
    bad_publication_date,
):
    frame = pd.DataFrame({
        "code": ["sh600000"],
        "trade_date": [date(2026, 12, 16)],
        "report_publish_date": [bad_publication_date],
        "roe": [12.5],
    })
    with pytest.raises(ValueError, match="report_publish_date"):
        calculate_factors(frame, factors=["roe"], normalize=False)


@pytest.mark.parametrize("bad_code", [600000, "", "   ", None])
def test_fundamental_factor_rejects_invalid_security_identity(bad_code):
    frame = pd.DataFrame({
        "code": [bad_code],
        "trade_date": [date(2026, 12, 16)],
        "report_publish_date": [date(2026, 12, 15)],
        "roe": [12.5],
    })
    with pytest.raises(ValueError, match="code"):
        calculate_factors(frame, factors=["roe"], normalize=False)



def test_composite_score_counts_valid_zero_weight_factors_in_coverage():
    from ashare.analysis.factor_service import calculate_composite_score

    frame = pd.DataFrame({
        "code": ["A", "B"],
        "trade_date": [date(2026, 12, 16)] * 2,
        "report_publish_date": [date(2026, 12, 15)] * 2,
        "roe": [10.0, 20.0],
        "profit_growth": [5.0, 15.0],
    })

    result = calculate_composite_score(
        frame,
        weights={"roe": 1.0, "profit_growth": 0.0},
    )

    assert result["factor_count"].tolist() == [2, 2]
    assert result["factor_coverage"].tolist() == pytest.approx([1.0, 1.0])


@pytest.mark.parametrize(
    "bad_n",
    [0, -1, True, False, float("nan"), float("inf"), float("-inf"), "3"],
)
def test_mad_winsorization_rejects_invalid_threshold(bad_n):
    from ashare.analysis.factor_normalizer import winsorize_mad

    with pytest.raises(ValueError, match="有限正数"):
        winsorize_mad(pd.Series([1.0, 2.0, 3.0]), n=bad_n)


@pytest.mark.parametrize("bad_weight", [True, np.bool_(True), np.bool_(False)])
def test_composite_score_rejects_boolean_weights(bad_weight):
    from ashare.analysis.factor_service import calculate_composite_score

    frame = pd.DataFrame({
        "code": ["A", "B"],
        "trade_date": [date(2026, 12, 16)] * 2,
        "report_publish_date": [date(2026, 12, 15)] * 2,
        "roe": [10.0, 20.0],
    })
    with pytest.raises(ValueError, match="权重"):
        calculate_composite_score(frame, weights={"roe": bad_weight})


def test_composite_score_normalizes_large_finite_weights_without_overflow():
    from ashare.analysis.factor_service import calculate_composite_score

    frame = pd.DataFrame({
        "code": ["A", "B"],
        "trade_date": [date(2026, 12, 16)] * 2,
        "report_publish_date": [date(2026, 12, 15)] * 2,
        "roe": [10.0, 20.0],
        "profit_growth": [5.0, 15.0],
    })
    result = calculate_composite_score(
        frame,
        weights={"roe": 1e308, "profit_growth": 1e308},
    )
    assert result["factor_coverage"].tolist() == pytest.approx([1.0, 1.0])
    assert result["composite_score"].notna().all()


def test_composite_score_rejects_integer_weights_outside_float_range():
    from ashare.analysis.factor_service import calculate_composite_score

    frame = pd.DataFrame({
        "code": ["A"],
        "trade_date": [date(2026, 12, 16)],
        "report_publish_date": [date(2026, 12, 15)],
        "roe": [10.0],
    })
    with pytest.raises(ValueError, match="权重"):
        calculate_composite_score(frame, weights={"roe": 10 ** 10000})
