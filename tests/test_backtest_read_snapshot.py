import sqlite3

from ashare.backtest import data_loader


def test_backtest_read_snapshot_pins_database_state_across_loader_reads(tmp_path, monkeypatch):
    path = tmp_path / "market.db"
    setup = sqlite3.connect(path)
    setup.execute("PRAGMA journal_mode=WAL")
    setup.execute("CREATE TABLE revisions (value INTEGER NOT NULL)")
    setup.execute("INSERT INTO revisions VALUES (1)")
    setup.commit()
    setup.close()
    monkeypatch.setattr(data_loader, "_database_path", lambda: path)

    with data_loader.backtest_read_snapshot() as snapshot:
        assert data_loader._readonly_connection() is snapshot
        assert snapshot.execute("SELECT value FROM revisions").fetchone()[0] == 1

        writer = sqlite3.connect(path)
        writer.execute("UPDATE revisions SET value=2")
        writer.commit()
        writer.close()

        # The snapshot must not observe a writer commit that happened after
        # its first read, even when later loader calls reuse the connection.
        assert data_loader._readonly_connection().execute(
            "SELECT value FROM revisions"
        ).fetchone()[0] == 1

    fresh = data_loader._readonly_connection()
    try:
        assert fresh.execute("SELECT value FROM revisions").fetchone()[0] == 2
    finally:
        fresh.close()


def test_backtest_read_snapshot_rejects_nesting(tmp_path, monkeypatch):
    path = tmp_path / "market.db"
    setup = sqlite3.connect(path)
    setup.execute("CREATE TABLE revisions (value INTEGER NOT NULL)")
    setup.commit()
    setup.close()
    monkeypatch.setattr(data_loader, "_database_path", lambda: path)

    with data_loader.backtest_read_snapshot():
        try:
            with data_loader.backtest_read_snapshot():
                raise AssertionError("nested snapshot should not be entered")
        except RuntimeError as exc:
            assert "嵌套" in str(exc)
        else:
            raise AssertionError("nested snapshot unexpectedly succeeded")
