"""Create the collect_task_items table without assuming fixed production row counts."""

from sqlalchemy import inspect, text

from upgrade_db import backup_database, get_migration_engine


def validate_preserved_counts(before, after):
    if before != after:
        raise RuntimeError(
            f"升级前后原有数据数量不一致：{before!r} -> {after!r}"
        )


def _upgrade_with_engine(engine, backup_path):
    print("迁移前备份：", backup_path)

    create_table_sql = """
    CREATE TABLE IF NOT EXISTS collect_task_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL,
        code VARCHAR(10) NOT NULL,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        fetched_count INTEGER NOT NULL DEFAULT 0,
        inserted_count INTEGER NOT NULL DEFAULT 0,
        updated_count INTEGER NOT NULL DEFAULT 0,
        error_message TEXT,
        started_at DATETIME,
        finished_at DATETIME,
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL,
        CONSTRAINT uq_collect_task_code UNIQUE (task_id, code),
        CONSTRAINT fk_collect_task_items_task
            FOREIGN KEY (task_id) REFERENCES collect_tasks(id)
    );
    """
    index_sql = [
        "CREATE INDEX IF NOT EXISTS idx_task_items_task_status "
        "ON collect_task_items (task_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_task_items_code "
        "ON collect_task_items (code)",
    ]

    with engine.begin() as connection:
        existing_tables = set(inspect(connection).get_table_names())
        missing = {"collect_tasks", "daily_bars"} - existing_tables
        if missing:
            raise RuntimeError(f"升级所需原表不存在：{sorted(missing)}")

        before_counts = {
            table: connection.execute(
                text(f"SELECT COUNT(*) FROM {table}")
            ).scalar_one()
            for table in ("collect_tasks", "daily_bars")
        }

        connection.execute(text(create_table_sql))
        for sql in index_sql:
            connection.execute(text(sql))

        after_counts = {
            table: connection.execute(
                text(f"SELECT COUNT(*) FROM {table}")
            ).scalar_one()
            for table in ("collect_tasks", "daily_bars")
        }
        validate_preserved_counts(before_counts, after_counts)

    inspector = inspect(engine)
    if "collect_task_items" not in inspector.get_table_names():
        raise RuntimeError("任务明细表创建失败")

    columns = inspector.get_columns("collect_task_items")
    indexes = inspector.get_indexes("collect_task_items")
    constraints = inspector.get_unique_constraints("collect_task_items")

    with engine.connect() as connection:
        item_count = connection.execute(
            text("SELECT COUNT(*) FROM collect_task_items")
        ).scalar_one()

    print("=" * 55)
    print("采集任务明细表升级检查")
    print("=" * 55)
    print("\n字段：")
    for column in columns:
        print(f"{column['name']:<20} {column['type']}")
    print("\n索引：")
    for index in indexes:
        print(index["name"], index["column_names"])
    print("\n唯一约束：")
    for constraint in constraints:
        print(constraint["name"], constraint["column_names"])
    print("\n数据验证：")
    print("任务明细记录数：", item_count)
    print("原采集任务数：", after_counts["collect_tasks"])
    print("原行情记录数：", after_counts["daily_bars"])
    print("\n升级成功！原有数据数量前后保持一致。")


def upgrade():
    """Back up first, then open a non-initializing migration engine."""
    backup_path = backup_database()
    migration_engine = get_migration_engine()
    try:
        _upgrade_with_engine(migration_engine, backup_path)
        return backup_path
    finally:
        migration_engine.dispose()


if __name__ == "__main__":
    upgrade()
