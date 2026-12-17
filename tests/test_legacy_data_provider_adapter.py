import pandas as pd

from ashare import data_provider as legacy_provider


def test_legacy_provider_adapter_delegates_history_to_baostock(monkeypatch):
    calls = {}

    class FakeProvider:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return False

        def get_daily_history(self, code, start_date, end_date, adjust_type):
            calls.update({
                "code": code,
                "start_date": start_date,
                "end_date": end_date,
                "adjust_type": adjust_type,
            })
            return pd.DataFrame([{
                "trade_date": pd.Timestamp("2020-01-02").date(),
                "open": 10.0,
                "high": 10.5,
                "low": 9.8,
                "close": 10.2,
                "volume": 1000,
                "amount": 10200,
            }])

    monkeypatch.setattr(
        legacy_provider,
        "BaostockProvider",
        FakeProvider,
    )
    result = legacy_provider.data_provider.get_daily_history(
        "600000",
        start_date="20200101",
        end_date="20200131",
        adjust="hfq",
    )

    assert calls == {
        "code": "sh.600000",
        "start_date": "2020-01-01",
        "end_date": "2020-01-31",
        "adjust_type": "hfq",
    }
    assert result.loc[0, "close"] == 10.2


def test_legacy_provider_adapter_rejects_unsupported_market():
    import pytest

    with pytest.raises(ValueError, match="沪深 A 股"):
        legacy_provider.data_provider.get_daily_history(
            "bj830001",
            start_date="20200101",
            end_date="20200131",
        )
