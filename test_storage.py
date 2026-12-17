
import pandas as pd
from sqlalchemy import select, func

from ashare.data.baostock_provider import BaostockProvider
from ashare.data.storage import upsert_daily_bars
from ashare.database import DailyBar, get_session


STOCKS = [
    ("sh.600000", "浦发银行"),
    ("sz.000001", "平安银行"),
]


def main():
    all_data = []

    # 只请求两只已经验证过的股票
    with BaostockProvider() as provider:
        for code, name in STOCKS:
            print(f"\n正在采集：{name}（{code}）")

            df = provider.get_daily_history(
                code=code,
                start_date="2025-01-01",
                end_date="2026-12-16",
            )

            print("获取记录：", len(df))
            all_data.append(df)

    data = pd.concat(all_data, ignore_index=True)

    print("\n行情采集完成，总记录数：", len(data))

    # 第一次入库
    print("\n========== 第一次入库 ==========")
    result1 = upsert_daily_bars(data)
    print("处理结果：", result1)

    # 第二次使用相同数据入库，不再次请求网络
    print("\n========== 第二次重复入库 ==========")
    result2 = upsert_daily_bars(data)
    print("处理结果：", result2)

    # 从数据库重新读取核对
    session = get_session()

    try:
        total = session.scalar(
            select(func.count()).select_from(DailyBar).where(
                DailyBar.code.in_(["sh600000", "sz000001"]),
                DailyBar.source == "baostock",
                DailyBar.adjust_type == "qfq",
            )
        )

        passed = session.scalar(
            select(func.count()).select_from(DailyBar).where(
                DailyBar.code.in_(["sh600000", "sz000001"]),
                DailyBar.source == "baostock",
                DailyBar.adjust_type == "qfq",
                DailyBar.quality_status == "passed",
            )
        )

        print("\n========== 数据库核对 ==========")
        print("目标行情记录数：", total)
        print("质量通过记录数：", passed)

        for code, name in [
            ("sh600000", "浦发银行"),
            ("sz000001", "平安银行"),
        ]:
            rows = session.execute(
                select(DailyBar)
                .where(
                    DailyBar.code == code,
                    DailyBar.source == "baostock",
                    DailyBar.adjust_type == "qfq",
                )
                .order_by(DailyBar.trade_date.desc())
                .limit(3)
            ).scalars().all()

            print(f"\n{name}最近3条数据库记录：")

            for row in rows:
                print(
                    row.code,
                    row.trade_date,
                    row.close,
                    row.source,
                    row.quality_status,
                )

    finally:
        session.close()

    print("\n入库测试结束。")


if __name__ == "__main__":
    main()
