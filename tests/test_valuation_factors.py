import pandas as pd

from ashare.analysis.factor_service import calculate_factors
from ashare.analysis.factor_registry import factor_registry
import ashare.analysis.valuation_factors  # noqa: F401


def test_point_in_time_market_valuation_factors_use_daily_snapshot_fields():
    data = pd.DataFrame([
        {
            "code": "sh600000",
            "trade_date": "2026-12-16",
            "pe_ttm": 10.0,
            "pb_mrq": 1.5,
            "ps_ttm": 2.0,
            "pcf_ncf_ttm": 0.8,
            "is_st": 0,
        },
        {
            "code": "sz000001",
            "trade_date": "2026-12-16",
            "pe_ttm": -5.0,
            "pb_mrq": 2.0,
            "ps_ttm": 3.0,
            "pcf_ncf_ttm": 1.2,
            "is_st": 1,
        },
    ])

    result = calculate_factors(
        data,
        [
            "market_pe_ttm",
            "market_pb_mrq",
            "market_ps_ttm",
            "market_pcf_ncf_ttm",
            "market_is_st",
        ],
        normalize=False,
    )

    assert result.loc[0, "market_pe_ttm"] == -10.0
    assert pd.isna(result.loc[1, "market_pe_ttm"])
    assert result.loc[0, "market_pb_mrq"] == -1.5
    assert result.loc[1, "market_pb_mrq"] == -2.0
    assert result.loc[0, "market_is_st"] == 0
    assert result.loc[1, "market_is_st"] == -1


def test_market_valuation_factor_definitions_do_not_require_report_publish_date():
    for name in (
        "market_pe_ttm",
        "market_pb_mrq",
        "market_ps_ttm",
        "market_pcf_ncf_ttm",
        "market_is_st",
    ):
        definition = factor_registry.get(name).definition
        assert "report_publish_date" not in definition.requires
