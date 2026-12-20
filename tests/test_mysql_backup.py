import gzip
import io
from pathlib import Path

import pytest

from ashare.data.mysql_backup import backup_mysql_database


class _DumpProcess:
    def __init__(self, *args, **kwargs):
        self.stdout = io.BytesIO(
            b"-- MySQL dump\nCREATE DATABASE stock1;\n"
            b"CREATE TABLE example (id INT PRIMARY KEY);\n"
        )

    def wait(self):
        return 0


def test_mysql_backup_creates_verified_local_and_export_copies(tmp_path, monkeypatch):
    import ashare.data.mysql_backup as module

    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/mysqldump")
    monkeypatch.setattr(module.subprocess, "Popen", _DumpProcess)
    local = tmp_path / "local"
    export = tmp_path / "export"

    result = backup_mysql_database(
        "mysql+pymysql://stock:secret@127.0.0.1:3306/stock1?charset=utf8mb4",
        local,
        export_dir=export,
        retention_days=30,
        min_free_bytes=1024,
    )
    local_file = Path(result["backup_path"])
    export_file = Path(result["exported_backup_path"])
    assert local_file.is_file() and export_file.is_file()
    assert local_file.read_bytes() == export_file.read_bytes()
    with gzip.open(local_file, "rb") as stream:
        assert b"CREATE TABLE example" in stream.read()
    assert Path(str(local_file) + ".sha256").is_file()
    assert result["format"] == "mysql-logical-sql-gzip"


def test_mysql_backup_rejects_sqlite_url(tmp_path, monkeypatch):
    import ashare.data.mysql_backup as module

    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/mysqldump")
    with pytest.raises(ValueError, match="只支持 MySQL"):
        backup_mysql_database("sqlite:///tmp/not-used.db", tmp_path)
