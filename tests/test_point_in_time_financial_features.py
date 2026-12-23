import pandas as pd

from ashare.ml.point_in_time import FINANCIAL_FIELDS, attach_point_in_time_fundamentals


def test_financial_snapshot_is_not_visible_before_announcement_date():
    bars = pd.DataFrame({
        "code": ["sh600000"] * 3,
        "trade_date": pd.to_datetime(["2024-04-25", "2024-04-26", "2024-04-29"]),
        "close": [10.0, 10.1, 10.2],
    })
    snapshot = {
        "code": "sh600000",
        "ann_date": pd.Timestamp("2024-04-26"),
        "report_period": pd.Timestamp("2024-03-31"),
        **{field: 1.0 for field in FINANCIAL_FIELDS},
    }
    joined = attach_point_in_time_fundamentals(bars, pd.DataFrame([snapshot]))
    assert pd.isna(joined.loc[0, "roe"])
    assert pd.isna(joined.loc[1, "roe"])
    assert joined.loc[2, "roe"] == 1.0


def test_financial_snapshot_join_is_isolated_by_stock_code():
    bars = pd.DataFrame({
        "code": ["sh600000", "sz000001"],
        "trade_date": pd.to_datetime(["2024-05-01", "2024-05-01"]),
    })
    snapshots = pd.DataFrame([
        {
            "code": "sh600000", "ann_date": pd.Timestamp("2024-04-01"),
            "report_period": pd.Timestamp("2023-12-31"),
            **{field: 3.0 for field in FINANCIAL_FIELDS},
        },
    ])
    joined = attach_point_in_time_fundamentals(bars, snapshots)
    values = joined.set_index("code")["roe"]
    assert values["sh600000"] == 3.0
    assert pd.isna(values["sz000001"])
