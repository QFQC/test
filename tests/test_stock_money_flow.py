from datetime import date

import pandas as pd
import pytest

from ashare.data.tushare_money_flow_provider import (
    FIELD_MAP,
    SOURCE,
    TushareMoneyFlowProvider,
    upsert_money_flow_rows,
)


class FakeTushare:
    def __init__(self, frame):
        self.frame = frame
        self.kwargs = None

    def moneyflow(self, **kwargs):
        self.kwargs = kwargs
        return self.frame


def _frame(**overrides):
    row = {
        "ts_code": "600000.SH",
        "trade_date": "20261221",
        "buy_sm_amount": 10.0,
        "sell_sm_amount": 8.0,
        "buy_md_amount": 20.0,
        "sell_md_amount": 18.0,
        "buy_lg_amount": 30.0,
        "sell_lg_amount": 25.0,
        "buy_elg_amount": 40.0,
        "sell_elg_amount": 35.0,
        "net_mf_amount": 14.0,
    }
    row.update(overrides)
    return pd.DataFrame([row])


def test_tushare_money_flow_provider_preserves_provider_fields_and_units():
    client = FakeTushare(_frame())
    provider = TushareMoneyFlowProvider(client=client)

    rows = provider.fetch_stock("sh600000", date(2026, 12, 1), date(2026, 12, 31))

    assert len(rows) == 1
    assert rows[0]["code"] == "sh600000"
    assert rows[0]["trade_date"] == date(2026, 12, 21)
    assert rows[0]["source"] == SOURCE
    assert rows[0]["buy_extra_large_amount"] == 40.0
    assert rows[0]["net_amount"] == 14.0
    assert client.kwargs["ts_code"] == "600000.SH"
    assert client.kwargs["fields"].split(",")[0:2] == ["ts_code", "trade_date"]


def test_tushare_money_flow_rejects_other_security_and_duplicate_dates():
    provider = TushareMoneyFlowProvider(client=FakeTushare(_frame(ts_code="000001.SZ")))
    with pytest.raises(ValueError, match="非请求证券代码"):
        provider.fetch_stock("sh600000", date(2026, 12, 1), date(2026, 12, 31))

    duplicate = pd.concat([_frame(), _frame()], ignore_index=True)
    provider = TushareMoneyFlowProvider(client=FakeTushare(duplicate))
    with pytest.raises(ValueError, match="重复交易日期"):
        provider.fetch_stock("sh600000", date(2026, 12, 1), date(2026, 12, 31))


def test_money_flow_upsert_rejects_untrusted_source_and_duplicate_rows():
    row = {
        "code": "sh600000",
        "trade_date": date(2026, 12, 21),
        "source": SOURCE,
        **{field: None for field in FIELD_MAP},
    }
    with pytest.raises(ValueError, match="重复记录"):
        upsert_money_flow_rows([row, row])
    row["source"] = "volume_proxy"
    with pytest.raises(ValueError, match="来源标识无效"):
        upsert_money_flow_rows([row])


def test_money_flow_api_is_registered_and_requires_authentication(monkeypatch):
    from fastapi.testclient import TestClient
    from ashare import web

    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    response = TestClient(web.app).get("/api/v1/stocks/sh600000/money-flow")
    assert response.status_code == 401
