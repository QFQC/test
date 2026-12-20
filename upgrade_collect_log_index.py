"""Safely add the collect_logs task/id lookup index.

This migration is opt-in and never creates a missing database. It resolves the
configured SQLite path unless an explicit --database path is supplied.
"""

import argparse
import sqlite3
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config" / "config.yaml"
INDEX_NAME = "idx_collect_logs_task_id_id"


def resolve_database_path(database_path=None):
    if database_path is not None:
        path = Path(database_path).expanduser()
    else:
        if not CONFIG.is_file():
            raise FileNotFoundError(f"找不到数据库配置：{CONFIG}")
        with CONFIG.open("r", encoding="utf-8-sig") as handle:
            config = yaml.safe_load(handle) or {}
        raw_path = (config.get("database") or {}).get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("config/config.yaml 缺少有效 database.path")
        path = Path(raw_path).expanduser()
    candidate = path if path.is_absolute() else ROOT / path
    if candidate.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    resolved = candidate.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{resolved}")
    return resolved


def backup_database(db_path):
    """Use the shared verified backup publisher for migration recovery points."""
    from ashare.data.legacy_sqlite_migration_guard import backup_database as create_managed_backup

    return create_managed_backup(db_path)


def upgrade(db_path):
    db_path = Path(db_path).expanduser()
    if db_path.is_symlink():
        raise RuntimeError("数据库迁移目标不能是符号链接")
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库不存在，拒绝自动创建：{db_path}")

    backup_path = backup_database(db_path)
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='collect_logs'"
        ).fetchone()
        if table is None:
            raise RuntimeError("collect_logs 表不存在，停止迁移")

        with conn:
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS {INDEX_NAME} "
                "ON collect_logs(task_id, id)"
            )

        index = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name=?",
            (INDEX_NAME,),
        ).fetchone()
        columns = [
            row[2]
            for row in conn.execute(f"PRAGMA index_info({INDEX_NAME})").fetchall()
        ]
        if index is None or columns != ["task_id", "id"]:
            raise RuntimeError(f"索引验证失败：{columns!r}")

        print("collect_logs 索引升级成功！")
        print("数据库：", db_path)
        print("备份：", backup_path)
        print("索引字段：", columns)
        return backup_path
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="安全升级 collect_logs 查询索引")
    parser.add_argument("--database", help="可选：显式指定 SQLite 数据库路径")
    args = parser.parse_args()
    upgrade(resolve_database_path(args.database))


if __name__ == "__main__":
    main()
