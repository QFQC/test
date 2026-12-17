
from ashare.data.baostock_provider import BaostockProvider


def main():
    stocks = [
        ("sh.600000", "浦发银行"),
        ("sz.000001", "平安银行"),
    ]

    with BaostockProvider() as provider:
        for code, name in stocks:
            print(f"\n测试：{name}（{code}）")

            df = provider.get_daily_history(
                code=code,
                start_date="2025-01-01",
                end_date="2026-12-16",
            )

            print("数据条数：", len(df))
            print("数据日期：", df["trade_date"].min(),
                  "至", df["trade_date"].max())
            print("数据来源：", df["source"].unique().tolist())
            print("复权方式：", df["adjust_type"].unique().tolist())
            print("字段：", df.columns.tolist())
            print("\n最近5条数据：")
            print(df.tail(5).to_string(index=False))

    print("\n两只股票适配器验证完成。")


if __name__ == "__main__":
    main()
