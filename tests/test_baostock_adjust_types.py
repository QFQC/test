import pytest

from ashare.data import baostock_provider


class _Result:
    error_code = "0"
    error_msg = ""
    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus", "pctChg",
    ]


@pytest.mark.parametrize(
    "adjust_type,expected_flag",
    [("hfq", "1"), ("qfq", "2"), ("none", "3")],
)
def test_baostock_history_maps_adjustment_types(
    monkeypatch,
    adjust_type,
    expected_flag,
):
    calls = {}

    def fake_query(code, fields, **kwargs):
        calls.update({"code": code, "fields": fields, **kwargs})
        return _Result()

    monkeypatch.setattr(
        baostock_provider.bs,
        "query_history_k_data_plus",
        fake_query,
    )
    provider = baostock_provider.BaostockProvider()
    provider.logged_in = True
    monkeypatch.setattr(
        provider,
        "_fetch_all_rows",
        lambda result: [[
            "2026-12-15", "sh.600000", "10", "10.5", "9.8",
            "10.2", "10.0", "10000", "102000", expected_flag, "1.2", "1", "2.0",
        ]],
    )

    frame = provider.get_daily_history(
        "sh.600000",
        "2026-12-15",
        "2026-12-16",
        adjust_type=adjust_type,
    )

    assert calls["adjustflag"] == expected_flag
    assert frame.loc[0, "adjust_type"] == adjust_type
    assert frame.loc[0, "code"] == "sh600000"
