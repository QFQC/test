
from sqlalchemy import inspect, text

from ashare.database import engine


def upgrade():
    """安全地新增采集任务明细表，不修改已有表。"""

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

        CONSTRAINT uq_collect_task_code
            UNIQUE (task_id, code),

        CONSTRAINT fk_collect_task_items_task
            FOREIGN KEY (task_id)
            REFERENCES collect_tasks(id)
    );
    """

    index_sql = [
        """
        CREATE INDEX IF NOT EXISTS idx_task_items_task_status
        ON collect_task_items (task_id, status);
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_task_items_code
        ON collect_task_items (code);
        """,
    ]

    with engine.begin() as connection:
        connection.execute(text(create_table_sql))

        for sql in index_sql:
            connection.execute(text(sql))

    inspector = inspect(engine)

    if "collect_task_items" not in inspector.get_table_names():
        raise RuntimeError("任务明细表创建失败")

    columns = inspector.get_columns("collect_task_items")
    indexes = inspector.get_indexes("collect_task_items")
    constraints = inspector.get_unique_constraints(
        "collect_task_items"
    )

    print("=" * 55)
    print("采集任务明细表升级检查")
    print("=" * 55)

    print("\n字段：")
    for column in columns:
        print(
            f"{column['name']:<20} "
            f"{column['type']}"
        )

    print("\n索引：")
    for index in indexes:
        print(index["name"], index["column_names"])

    print("\n唯一约束：")
    for constraint in constraints:
        print(
            constraint["name"],
            constraint["column_names"]
        )

    with engine.connect() as connection:
        count = connection.execute(
            text("SELECT COUNT(*) FROM collect_task_items")
        ).scalar_one()

        old_tasks = connection.execute(
            text("SELECT COUNT(*) FROM collect_tasks")
        ).scalar_one()

        old_bars = connection.execute(
            text("SELECT COUNT(*) FROM daily_bars")
        ).scalar_one()

    print("\n数据验证：")
    print("任务明细记录数：", count)
    print("原采集任务数：", old_tasks)
    print("原行情记录数：", old_bars)

    if old_tasks != 2 or old_bars != 946:
        raise RuntimeError(
            "原有数据数量与升级前记录不一致，请停止后续操作"
        )

    print("\n升级成功！原有数据未被修改。")


if __name__ == "__main__":
    upgrade()
