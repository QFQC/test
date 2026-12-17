import sqlite3
from pathlib import Path

import pytest

from ashare.backtest import data_loader


def test_backtest_loader_uses_sqlite_readonly_uri():
    source = Path(data_loader.__file__).read_text(encoding="utf-8")
    assert "?mode=ro" in source
    assert "uri=True" in source
    assert "from ashare.database" not in source
    assert "import ashare.database" not in source


def test_backtest_loader_connection_rejects_writes(tmp_path, monkeypatch):
    db_path = tmp_path / "readonly_test.db"
    setup = sqlite3.connect(db_path)
    try:
        setup.execute("CREATE TABLE sample (value INTEGER)")
        setup.execute("INSERT INTO sample(value) VALUES (1)")
        setup.commit()
    finally:
        setup.close()

    monkeypatch.setattr(data_loader, "_database_path", lambda: db_path)
    conn = data_loader._readonly_connection()
    try:
        assert conn.execute("SELECT value FROM sample").fetchone()["value"] == 1
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO sample(value) VALUES (2)")
    finally:
        conn.close()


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

    start = date(2025, 1, 1)
    end = date(2025, 1, 31)
    with pytest.raises(ValueError, match="非空"):
        data_loader.load_backtest_data(start, end, codes=[])
    with pytest.raises(ValueError, match="重复"):
        data_loader.load_backtest_data(
            start, end, codes=["sh600000", "sh600000"]
        )
    with pytest.raises(ValueError, match="空代码"):
        data_loader.load_backtest_data(start, end, codes=["sh600000", " "])
    with pytest.raises(ValueError, match="adjust_type"):
        data_loader.load_backtest_data(
            start, end, codes=["sh600000"], adjust_type="raw"
        )


def test_global_data_provider_config_uses_baostock():
    from pathlib import Path
    import yaml

    project_root = Path(__file__).resolve().parents[1]
    config = yaml.safe_load(
        (project_root / "config" / "config.yaml").read_text(encoding="utf-8")
    )
    assert config["data"]["provider"] == "baostock"


def test_backtest_loader_uses_application_config_file_precedence(tmp_path, monkeypatch):
    import yaml
    from ashare import config as application_config

    config_path = tmp_path / "root-config.yaml"
    database_path = tmp_path / "custom" / "market.db"
    config_path.write_text(
        yaml.safe_dump({"database": {"path": str(database_path)}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(application_config, "CONFIG_FILE", config_path)

    assert data_loader._database_path() == database_path.resolve()
