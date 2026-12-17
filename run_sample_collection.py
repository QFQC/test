
from ashare.data.collection_service import (
    collect_daily_bars,
    get_task_detail,
)


def main():
    result = collect_daily_bars(
        codes=[
            "sh.600000",
            "sz.000001",
        ],
        start_date="2025-01-01",
        end_date="2026-12-16",
    )

    print("\n========== 采集任务结果 ==========")
    print(result)

    print("\n========== 任务详情与日志 ==========")

    detail = get_task_detail(result["task_id"])

    if detail:
        print("任务信息：")
        print(detail["task"])

        print("\n采集日志：")
        for log in detail["logs"]:
            print(log)


if __name__ == "__main__":
    main()
