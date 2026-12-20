from pathlib import Path

import pytest

from ashare.backtest import data_loader


def test_backtest_loader_uses_mysql_sqlalchemy_session_layer():
    source = Path(data_loader.__file__).read_text(encoding="utf-8")
    assert "from ashare.database import" in source
    assert "SessionLocal" in source
    assert "select(DailyBar)" in source
    assert "_readonly_connection" not in source
    assert "?mode=ro" not in source


def test_backtest_loader_does_not_expose_sqlite_connection_helpers():
    assert not hasattr(data_loader, "_readonly_connection")
    assert not hasattr(data_loader, "_database_path")


def test_forbidden_eastmoney_history_endpoint_is_absent_from_runtime():
    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path in root.rglob("*.py"):
        if "tests" in path.relative_to(root).parts:
            continue
        source = path.read_text(encoding="utf-8-sig")
        if "stock_zh_a_hist_em" in source or "import akshare" in source:
            offenders.append(path.relative_to(root).as_posix())
    assert offenders == []


def test_backtest_loader_rejects_empty_or_ambiguous_code_filters():
    from datetime import date

    start, end = date(2025, 1, 1), date(2025, 1, 31)
    with pytest.raises(ValueError, match="非空"):
        data_loader.load_backtest_data(start, end, codes=[])
    with pytest.raises(ValueError, match="重复"):
        data_loader.load_backtest_data(start, end, codes=["sh600000", "sh600000"])
    with pytest.raises(ValueError, match="空代码"):
        data_loader.load_backtest_data(start, end, codes=["sh600000", " "])
    with pytest.raises(ValueError, match="adjust_type"):
        data_loader.load_backtest_data(start, end, codes=["sh600000"], adjust_type="raw")


def test_global_data_provider_config_uses_baostock():
    import yaml

    root = Path(__file__).resolve().parents[1]
    config = yaml.safe_load((root / "config" / "config.yaml").read_text(encoding="utf-8"))
    assert config["data"]["provider"] == "baostock"


def test_production_database_configuration_requires_mysql():
    root = Path(__file__).resolve().parents[1]
    source = (root / "ashare" / "database.py").read_text(encoding="utf-8")
    assert "STOCK1_REQUIRE_MYSQL" in source
    assert "mysql" in source.lower()
