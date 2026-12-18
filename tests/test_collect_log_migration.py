import sqlite3
from pathlib import Path

import upgrade_collect_log_index


def test_collect_log_index_upgrade_creates_and_verifies_index(tmp_path, monkeypatch):
    database = tmp_path / "market.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE TABLE collect_logs (id INTEGER PRIMARY KEY, task_id INTEGER, message TEXT)"
        )
        connection.execute(
            "INSERT INTO collect_logs(task_id, message) VALUES (7, 'existing row')"
        )
        connection.commit()
    finally:
        connection.close()

    expected_backup = tmp_path / "market_backup.db"
    backup_calls = []

    def fake_backup(path):
        backup_calls.append(Path(path))
        return expected_backup

    monkeypatch.setattr(upgrade_collect_log_index, "backup_database", fake_backup)

    result = upgrade_collect_log_index.upgrade(database)

    assert result == expected_backup
    assert backup_calls == [database]
    connection = sqlite3.connect(database)
    try:
        index = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name=?",
            (upgrade_collect_log_index.INDEX_NAME,),
        ).fetchone()
        columns = [
            row[2]
            for row in connection.execute(
                f"PRAGMA index_info({upgrade_collect_log_index.INDEX_NAME})"
            ).fetchall()
        ]
        assert index == (upgrade_collect_log_index.INDEX_NAME,)
        assert columns == ["task_id", "id"]
        assert connection.execute(
            "SELECT task_id, message FROM collect_logs"
        ).fetchall() == [(7, "existing row")]
    finally:
        connection.close()


def test_collect_log_index_upgrade_is_idempotent(tmp_path, monkeypatch):
    database = tmp_path / "market.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE TABLE collect_logs (id INTEGER PRIMARY KEY, task_id INTEGER)"
        )
        connection.commit()
    finally:
        connection.close()

    monkeypatch.setattr(
        upgrade_collect_log_index, "backup_database", lambda _path: tmp_path / "backup.db"
    )
    upgrade_collect_log_index.upgrade(database)
    upgrade_collect_log_index.upgrade(database)

    connection = sqlite3.connect(database)
    try:
        indexes = connection.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name=?",
            (upgrade_collect_log_index.INDEX_NAME,),
        ).fetchone()[0]
        assert indexes == 1
    finally:
        connection.close()
