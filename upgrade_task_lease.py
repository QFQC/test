
from sqlalchemy import inspect, text

from ashare.database import engine
from upgrade_db import backup_database


def upgrade():
    """为采集任务增加执行权和心跳字段，不修改已有业务数据。"""
    backup_path = backup_database()
    print("迁移前备份：", backup_path)

    with engine.begin() as connection:
        # 读取当前字段，确保脚本可以重复执行
        columns = {
            row[1]
            for row in connection.execute(
                text("PRAGMA table_info(collect_tasks)")
            ).fetchall()
        }

        if not columns:
            raise RuntimeError("collect_tasks 表不存在，停止升级")

        # 升级前记录数据数量
        before_tasks = connection.execute(
            text("SELECT COUNT(*) FROM collect_tasks")
        ).scalar_one()

        before_bars = connection.execute(
            text("SELECT COUNT(*) FROM daily_bars")
        ).scalar_one()

        before_items = connection.execute(
            text("SELECT COUNT(*) FROM collect_task_items")
        ).scalar_one()

        # 新增字段：当前执行者标识
        if "worker_id" not in columns:
            connection.execute(text(
                "ALTER TABLE collect_tasks "
                "ADD COLUMN worker_id VARCHAR(100)"
            ))

        # 新增字段：最近心跳时间
        if "heartbeat_at" not in columns:
            connection.execute(text(
                "ALTER TABLE collect_tasks "
                "ADD COLUMN heartbeat_at DATETIME"
            ))

        # 新增字段：执行权版本号
        if "lease_version" not in columns:
            connection.execute(text(
                "ALTER TABLE collect_tasks "
                "ADD COLUMN lease_version INTEGER NOT NULL DEFAULT 0"
            ))

        # 建立状态与心跳联合索引
        connection.execute(text("""
            CREATE INDEX IF NOT EXISTS
            idx_collect_tasks_status_heartbeat
            ON collect_tasks (status, heartbeat_at)
        """))

        # 升级后再次检查数据数量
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

    # 事务提交后重新检查结构
    inspector = inspect(engine)
    columns = inspector.get_columns("collect_tasks")
    indexes = inspector.get_indexes("collect_tasks")

    print("=" * 55)
    print("采集任务执行权字段升级检查")
    print("=" * 55)

    print("\ncollect_tasks 字段：")
    for column in columns:
        print(column["name"], column["type"])

    print("\ncollect_tasks 索引：")
    for index in indexes:
        print(index["name"], index["column_names"])

    print("\n数据数量验证：")
    print("采集任务：", after_tasks)
    print("任务明细：", after_items)
    print("日线记录：", after_bars)

    print("\n升级成功！")


if __name__ == "__main__":
    upgrade()
