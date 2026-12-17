
import baostock as bs
import pandas as pd


def test_stock(code, start_date, end_date):
    """测试单只股票的历史日线行情。"""

    print(f"\n开始测试：{code}")

    rs = bs.query_history_k_data_plus(
        code,
        "date,code,open,high,low,close,"
        "volume,amount,adjustflag,tradestatus,pctChg",
        start_date=start_date,
        end_date=end_date,
        frequency="d",
        adjustflag="2",
    )

    if rs.error_code != "0":
        raise RuntimeError(
            f"行情查询失败：{rs.error_code} {rs.error_msg}"
        )

    rows = []

    while rs.next():
        rows.append(rs.get_row_data())

    df = pd.DataFrame(rows, columns=rs.fields)

    if df.empty:
        raise ValueError(f"{code}没有返回行情数据")

    # 数值字段转换
    numeric_columns = [
        "open", "high", "low", "close",
        "volume", "amount", "pctChg"
    ]

    for col in numeric_columns:
        df[col] = pd.to_numeric(
            df[col], errors="coerce"
        )

    # 基础质量检查
    price_ok = (
        df[["open", "high", "low", "close"]]
        .notna()
        .all(axis=1)
        & (df["open"] > 0)
        & (df["high"] > 0)
        & (df["low"] > 0)
        & (df["close"] > 0)
        & (df["high"] >= df["low"])
    )

    if not price_ok.all():
        raise ValueError(
            f"{code}存在无效价格记录，暂不通过测试"
        )

    if df["date"].duplicated().any():
        raise ValueError(f"{code}存在重复交易日期")

    print("记录数量：", len(df))
    print("日期范围：", df["date"].min(), "至", df["date"].max())
    print("价格检查：通过")
    print("重复日期检查：通过")
    print(df.tail(5).to_string(index=False))

    return df


def main():
    login_result = bs.login()

    if login_result.error_code != "0":
        raise RuntimeError(
            f"Baostock 登录失败：{login_result.error_msg}"
        )

    try:
        # 仅测试两只股票，不进行全市场请求
        test_stock(
            "sh.600000",
            "2025-01-01",
            "2026-12-16"
        )

        test_stock(
            "sz.000001",
            "2025-01-01",
            "2026-12-16"
        )

        print("\n沪深历史行情备用数据源测试完成！")

    finally:
        bs.logout()


if __name__ == "__main__":
    main()
