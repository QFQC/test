
from datetime import date

from sqlalchemy import select, delete

from ashare.database import (
    SessionLocal,
    CollectTask,
    CollectTaskItem,
)

session = SessionLocal()

try:
    # 创建测试任务
    task = CollectTask(
        task_type="daily_bars_test",
        source="baostock",
        status="running",
        total_count=2,
        success_count=0,
        failed_count=0,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 10),
    )

    session.add(task)
    session.flush()

    task_id = task.id

    # 创建两条测试明细
    session.add_all([
        CollectTaskItem(
            task_id=task_id,
            code="sh600000",
            status="pending",
            fetched_count=0,
            inserted_count=0,
            updated_count=0,
        ),
        CollectTaskItem(
            task_id=task_id,
            code="sz000001",
            status="pending",
            fetched_count=0,
            inserted_count=0,
            updated_count=0,
        ),
    ])

    session.commit()

    print("测试任务创建成功，ID：", task_id)

    # 验证任务和明细
    task = session.get(CollectTask, task_id)

    items = session.scalars(
        select(CollectTaskItem)
        .where(CollectTaskItem.task_id == task_id)
        .order_by(CollectTaskItem.code)
    ).all()

    print("任务总数：", task.total_count)
    print("明细数量：", len(items))

    for item in items:
        print(
            item.code,
            item.status,
            item.fetched_count,
            item.inserted_count,
            item.updated_count,
        )

    assert len(items) == 2
    assert all(item.status == "pending" for item in items)

    print("任务与明细关联验证通过")

    # 清理本次测试产生的数据
    session.execute(
        delete(CollectTaskItem).where(
            CollectTaskItem.task_id == task_id
        )
    )
    session.execute(
        delete(CollectTask).where(
            CollectTask.id == task_id
        )
    )
    session.commit()

    print("测试数据已清理")

except Exception:
    session.rollback()
    raise

finally:
    session.close()
