"""Persist the price-adjustment convention on each collection task."""

from sqlalchemy import inspect, text

from upgrade_db import backup_database, get_migration_engine


def _upgrade_with_engine(engine, backup_path):
    print("迁移前备份：", backup_path)

    with engine.begin() as connection:
        columns = {
            row[1]
            for row in connection.execute(
                text("PRAGMA table_info(collect_tasks)")
            ).fetchall()
        }
        if not columns:
            raise RuntimeError("collect_tasks 表不存在，停止升级")

        before_tasks = connection.execute(
            text("SELECT COUNT(*) FROM collect_tasks")
        ).scalar_one()
        before_bars = connection.execute(
            text("SELECT COUNT(*) FROM daily_bars")
        ).scalar_one()
        before_items = connection.execute(
            text("SELECT COUNT(*) FROM collect_task_items")
        ).scalar_one()

        if "adjust_type" not in columns:
            connection.execute(text(
                "ALTER TABLE collect_tasks "
                "ADD COLUMN adjust_type VARCHAR(8) NOT NULL DEFAULT 'qfq' "
                "CHECK (adjust_type IN ('qfq', 'hfq', 'none'))"
            ))

        invalid = connection.execute(text(
            "SELECT COUNT(*) FROM collect_tasks "
            "WHERE adjust_type NOT IN ('qfq', 'hfq', 'none') "
            "OR adjust_type IS NULL"
        )).scalar_one()
        if invalid:
            raise RuntimeError(
                f"发现 {invalid} 条采集任务的复权口径无效，停止升级"
            )

        after_tasks = connection.execute(
            text("SELECT COUNT(*) FROM collect_tasks")
        ).scalar_one()
        after_bars = connection.execute(
            text("SELECT COUNT(*) FROM daily_bars")
        ).scalar_one()
        after_items = connection.execute(
            text("SELECT COUNT(*) FROM collect_task_items")
        ).scalar_one()

        if (
            before_tasks != after_tasks
            or before_bars != after_bars
            or before_items != after_items
        ):
            raise RuntimeError("升级前后数据数量不一致，事务将回滚")

    inspector = inspect(engine)
    columns = inspector.get_columns("collect_tasks")
    print("=" * 55)
    print("采集任务复权类型字段升级检查")
    print("=" * 55)
    for column in columns:
        if column["name"] == "adjust_type":
            print(column["name"], column["type"], column["nullable"])
    print("采集任务：", after_tasks)
    print("任务明细：", after_items)
    print("日线记录：", after_bars)
    print("升级成功！")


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
