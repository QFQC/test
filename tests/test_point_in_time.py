import pandas as pd

from ashare.ml.point_in_time import (
    PIT_SNAPSHOT_MARKER,
    attach_point_in_time_fundamentals,
)


def _snapshot(code, ann_date, roe=None, **overrides):
    row = {
        "code": code,
        "ann_date": ann_date,
        "report_period": "2024-03-31",
        "roe": roe,
        "debt_to_assets": None,
        "revenue_growth": None,
        "profit_growth": None,
        "gross_margin": None,
        "current_ratio": None,
        "quick_ratio": None,
        "operating_cashflow_to_revenue": None,
        "eps": None,
        "bps": None,
    }
    row.update(overrides)
    return row


def test_point_in_time_fundamentals_excludes_same_day_announcement():
    bars = pd.DataFrame([
        {"code": "600000", "trade_date": "2024-04-25", "close": 10.0},
        {"code": "600000", "trade_date": "2024-04-26", "close": 10.2},
    ])
    snapshots = pd.DataFrame([_snapshot("600000", "2024-04-25", roe=0.12)])

    result = attach_point_in_time_fundamentals(bars, snapshots)

    assert not bool(result.loc[0, PIT_SNAPSHOT_MARKER])
    assert bool(result.loc[1, PIT_SNAPSHOT_MARKER])
    assert pd.isna(result.loc[0, "roe"])
    assert result.loc[1, "roe"] == 0.12


def test_point_in_time_fundamentals_marks_each_row_and_rejects_empty_snapshot_values():
    bars = pd.DataFrame([
        {"code": "600000", "trade_date": "2024-04-24"},
        {"code": "600000", "trade_date": "2024-04-26"},
        {"code": "600000", "trade_date": "2024-05-02"},
    ])
    snapshots = pd.DataFrame([
        _snapshot("600000", "2024-04-25", roe=0.12),
        _snapshot("600000", "2024-05-01"),
    ])

    result = attach_point_in_time_fundamentals(bars, snapshots)

    assert result[PIT_SNAPSHOT_MARKER].tolist() == [False, True, False]


def test_point_in_time_fundamentals_fails_closed_when_snapshots_are_empty():
    bars = pd.DataFrame([
        {"code": "600000", "trade_date": "2024-04-26"},
        {"code": "000001", "trade_date": "2024-04-26"},
    ])

    result = attach_point_in_time_fundamentals(bars, pd.DataFrame())

    assert result[PIT_SNAPSHOT_MARKER].tolist() == [False, False]
