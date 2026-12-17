import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "data" / "ashare.db"
INDEX_NAME = "idx_collect_logs_task_id_id"


def main():
    if not DB_PATH.exists():
        raise FileNotFoundError(f"数据库不存在：{DB_PATH}")

    conn = sqlite3.connect(DB_PATH, timeout=30)

    try:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'collect_logs'
        """).fetchone()

        if table is None:
            raise RuntimeError("collect_logs 表不存在，停止迁移")

        conn.execute(f"""
            CREATE INDEX IF NOT EXISTS {INDEX_NAME}
            ON collect_logs(task_id, id)
        """)

        conn.commit()

        index = conn.execute("""
            SELECT name, sql
            FROM sqlite_master
            WHERE type = 'index'
              AND name = ?
        """, (INDEX_NAME,)).fetchone()

        if index is None:
            raise RuntimeError("索引创建失败")

        columns = [
            row[2]
            for row in conn.execute(
                f"PRAGMA index_info({INDEX_NAME})"
            ).fetchall()
        ]

        if columns != ["task_id", "id"]:
            raise RuntimeError(
                f"索引字段不正确：{columns}"
            )

        print("collect_logs 索引升级成功！")
        print("索引名称：", index[0])
        print("索引字段：", columns)

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


if __name__ == "__main__":
    main()
