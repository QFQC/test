
import re
from datetime import date

import akshare as ak
import pandas as pd


class AShareDataProvider:
    """A股数据接口：新浪股票列表 + AKShare历史行情。"""

    def get_stock_list(self):
        """通过新浪接口获取股票列表，并统一股票代码。"""

        try:
            df = ak.stock_zh_a_spot_sina()

            if df is None or df.empty:
                raise ValueError("新浪接口返回空数据")

            required = ["代码", "名称"]

            for col in required:
                if col not in df.columns:
                    raise ValueError(f"缺少字段：{col}")

            result = df[["代码", "名称"]].copy()

            # 识别交易所前缀
            result["market"] = (
                result["代码"]
                .astype(str)
                .str.extract(r"^(sh|sz|bj)", flags=re.I)[0]
                .str.lower()
            )

            # 转换为标准六位股票代码
            result["code"] = (
                result["代码"]
                .astype(str)
                .str.replace(r"^(sh|sz|bj)", "", regex=True)
            )

            # 只保留标准六位数字代码
            mask = (
                result["code"].str.fullmatch(r"\d{6}")
                & result["market"].notna()
            )

            result = result.loc[
                mask, ["code", "名称", "market"]
            ].copy()

            result = result.rename(
                columns={"名称": "name"}
            )

            result["name"] = result["name"].astype(str)

            result = result.drop_duplicates(
                subset=["code"]
            )

            return result.sort_values(
                "code"
            ).reset_index(drop=True)

        except Exception as e:
            raise RuntimeError(
                f"获取A股股票列表失败：{e}"
            ) from e

    def get_daily_history(
        self,
        code,
        start_date="20200101",
        end_date=None,
        adjust="qfq",
    ):
        """获取指定股票的历史日线行情。"""

        try:
            code = str(code).zfill(6)

            if end_date is None:
                end_date = date.today().strftime("%Y%m%d")

            df = ak.stock_zh_a_hist_em(
                symbol=code,
                period="daily",
                start_date=start_date,
                end_date=end_date,
                adjust=adjust,
            )

            if df is None or df.empty:
                raise ValueError(
                    f"{code}没有返回历史行情"
                )

            df = df.rename(
                columns={
                    "日期": "trade_date",
                    "开盘": "open",
                    "收盘": "close",
                    "最高": "high",
                    "最低": "low",
                    "成交量": "volume",
                    "成交额": "amount",
                }
            )

            required = [
                "trade_date",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
            ]

            missing = [
                col for col in required
                if col not in df.columns
            ]

            if missing:
                raise ValueError(
                    f"行情缺少字段：{missing}"
                )

            df = df[required].copy()

            df["trade_date"] = pd.to_datetime(
                df["trade_date"], errors="coerce"
            ).dt.date

            numeric_cols = [
                "open", "high", "low",
                "close", "volume", "amount",
            ]

            for col in numeric_cols:
                df[col] = pd.to_numeric(
                    df[col], errors="coerce"
                )

            df = df.dropna(
                subset=[
                    "trade_date", "open",
                    "high", "low", "close"
                ]
            )

            # 排除明显异常价格
            df = df[
                (df["open"] > 0)
                & (df["high"] > 0)
                & (df["low"] > 0)
                & (df["close"] > 0)
            ]

            return df.sort_values(
                "trade_date"
            ).reset_index(drop=True)

        except Exception as e:
            raise RuntimeError(
                f"获取股票 {code} 历史行情失败：{e}"
            ) from e


# 创建数据接口实例
data_provider = AShareDataProvider()
