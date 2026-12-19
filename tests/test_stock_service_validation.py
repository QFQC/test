import pandas as pd
import pytest

from ashare.data.stock_service import (
    _build_industry_map,
    _prepare_stock_records,
    normalize_stock_code,
)


def _basic(status=1):
    return pd.DataFrame([{
        "code": "sh.600000",
        "code_name": "浦发银行",
        "ipoDate": "1999-11-10",
        "outDate": "",
        "type": 1,
        "status": status,
    }])


def test_stock_code_normalization_requires_exchange_prefix():
    assert normalize_stock_code("SH.600000") == "sh600000"
    assert normalize_stock_code("sz000001") == "sz000001"
    with pytest.raises(ValueError, match="股票代码必须是字符串"):
        normalize_stock_code(600000)
    with pytest.raises(ValueError, match="格式"):
        normalize_stock_code("600000")


def test_stock_basic_records_normalize_board_and_listing_status():
    records = _prepare_stock_records(_basic(), industry_df=None)
    assert records == [{
        "code": "sh600000",
        "name": "浦发银行",
        "market": "sh",
        "board": "沪市主板",
        "listing_date": pd.Timestamp("1999-11-10").date(),
        "delisting_date": None,
        "listing_status": "listed",
        "source": "baostock",
        "updated_at": records[0]["updated_at"],
    }]


def test_stock_basic_rejects_non_binary_listing_status():
    with pytest.raises(ValueError, match="上市状态无效"):
        _prepare_stock_records(_basic(status=1.5))


def test_stock_basic_rejects_duplicate_codes_after_normalization():
    frame = pd.concat([
        _basic(),
        _basic().assign(code="sh600000"),
    ], ignore_index=True)
    with pytest.raises(ValueError, match="重复代码"):
        _prepare_stock_records(frame)


def test_industry_map_rejects_duplicate_stock_records():
    frame = pd.DataFrame([
        {"code": "sh.600000", "industry": "银行", "industryClassification": "金融"},
        {"code": "sh600000", "industry": "其他", "industryClassification": "其他"},
    ])
    with pytest.raises(ValueError, match="行业数据存在重复"):
        _build_industry_map(frame)



def test_sync_stock_basic_upserts_stock_and_industry_fields():
    from ashare.data.stock_service import sync_stock_basic
    from ashare.database import SessionLocal, Stock

    first = sync_stock_basic(
        _basic(),
        industry_df=pd.DataFrame([{
            "code": "sh.600000", "industry": "银行",
            "industryClassification": "金融",
        }]),
    )
    assert first["processed"] == 1

    updated = sync_stock_basic(
        _basic().assign(code_name="浦发银行股份有限公司"),
        industry_df=pd.DataFrame([{
            "code": "sh.600000", "industry": "股份制银行",
            "industryClassification": "金融",
        }]),
    )
    assert updated["processed"] == 1

    with SessionLocal() as session:
        stock = session.get(Stock, "sh600000")
        assert stock.name == "浦发银行股份有限公司"
        assert stock.industry == "股份制银行"
        assert stock.industry_classification == "金融"



def test_stock_master_cli_registers_default_sources_before_refresh(monkeypatch):
    import ashare.data.stock_master_cli as cli
    import ashare.source_manager as source_manager

    calls = []
    monkeypatch.setattr(
        source_manager, "register_default_sources",
        lambda: calls.append("register_sources") or ["baostock"],
    )
    monkeypatch.setattr(
        cli, "refresh_stock_basic",
        lambda: calls.append("refresh_stock_master") or {"processed": 1},
    )

    assert cli.main(["refresh"]) == 0
    assert calls == ["register_sources", "refresh_stock_master"]
