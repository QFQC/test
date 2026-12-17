
import pandas as pd

from sqlalchemy import select

from ashare.database import DailyBar, SessionLocal
from ashare.data.storage import upsert_daily_bars


session = SessionLocal()

try:
    # 选取一条已有行情
    original = session.scalar(
        select(DailyBar)
        .where(DailyBar.source == "baostock")
        .order_by(DailyBar.trade_date.desc())
    )

    if original is None:
        raise RuntimeError("没有找到可用于测试的行情记录")

    code = original.code
    trade_date = original.trade_date
    original_close = float(original.close)

    print("测试股票：", code)
    print("交易日期：", trade_date)
    print("原始收盘价：", original_close)

    # 构造临时测试数据
    test_df = pd.DataFrame([{
        "code": code,
        "trade_date": trade_date,
        "open": float(original.open),
        "high": float(original.high),
        "low": float(original.low),
        "close": (float(original.high) + float(original.low)) / 2,
        "volume": float(original.volume),
        "amount": float(original.amount),
        "source": original.source,
        "adjust_type": original.adjust_type,
    }])

    # 注意：必须放在 test_df 构造之后
    session.rollback()

    try:
        with session.begin():
            result = upsert_daily_bars(
                test_df,
                session=session,
            )

            print("事务内 UPSERT 结果：", result)

            raise RuntimeError("主动触发回滚测试")

    except RuntimeError as exc:
        if str(exc) != "主动触发回滚测试":
            raise
        print("已主动触发事务回滚")

    # 重新读取数据库中的收盘价
    session.expire_all()

    restored = session.scalar(
        select(DailyBar).where(
            DailyBar.code == code,
            DailyBar.trade_date == trade_date,
            DailyBar.source == "baostock",
            DailyBar.adjust_type == original.adjust_type,
        )
    )

    restored_close = float(restored.close)

    print("回滚后收盘价：", restored_close)

    assert restored_close == original_close

    print("事务回滚测试通过，原始行情未被修改")

finally:
    session.close()
