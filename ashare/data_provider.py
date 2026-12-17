import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from ashare.data.baostock_provider import BaostockProvider


def normalize_stock_code(value):
    if not isinstance(value, str):
        raise ValueError(f"股票代码必须是字符串：{value!r}")
    code = value.strip().lower()
    if code.startswith(("sh.", "sz.", "bj.")):
        code = code.replace(".", "", 1)
    if (
        len(code) != 8
        or code[:2] not in {"sh", "sz", "bj"}
        or not code[2:].isdigit()
    ):
        raise ValueError(f"不支持的股票代码格式：{value!r}")
    return code


class AShareDataProvider:
    """兼容旧调用方式的 Baostock 适配器，不调用东方财富历史行情接口。"""

    @staticmethod
    def _normalize_provider_code(value):
        code = str(value).strip().lower()
        if re.fullmatch(r"\d{6}", code):
            if code.startswith("6"):
                code = f"sh.{code}"
            elif code.startswith(("0", "3")):
                code = f"sz.{code}"
            else:
                raise ValueError(
                    f"无法从六位代码识别沪深交易所：{value!r}"
                )

        normalized = normalize_stock_code(code)
        market = normalized[:2]
        if market not in {"sh", "sz"}:
            raise ValueError(
                f"当前 Baostock 适配器仅支持沪深 A 股：{value!r}"
            )
        return f"{market}.{normalized[2:]}"

    @staticmethod
    def _normalize_date(value, field_name):
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        text = str(value).strip()
        if re.fullmatch(r"\d{8}", text):
            return datetime.strptime(text, "%Y%m%d").date().isoformat()
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError as exc:
            raise ValueError(
                f"{field_name} 必须是 YYYY-MM-DD 或 YYYYMMDD"
            ) from exc

    def get_stock_list(self):
        """通过 Baostock 获取普通股票列表，输出六位代码和交易所。"""
        with BaostockProvider() as provider:
            frame = provider.query_stock_basic()

        if frame is None or frame.empty:
            raise ValueError("Baostock 股票基础信息为空")

        required = {"code", "code_name", "type"}
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(
                f"Baostock 股票基础信息缺少字段：{sorted(missing)}"
            )

        frame = frame.copy()
        frame = frame.dropna(subset=["code", "code_name"])
        frame["code_name"] = frame["code_name"].astype(str).str.strip()
        frame["type"] = pd.to_numeric(frame["type"], errors="coerce")
        frame = frame.loc[
            (frame["type"] == 1) & (frame["code_name"] != "")
        ].copy()
        if frame.empty:
            raise ValueError("Baostock 未返回有效普通股票")

        normalized = [
            normalize_stock_code(value)
            for value in frame["code"]
        ]
        result = pd.DataFrame({
            "code": [value[2:] for value in normalized],
            "name": frame["code_name"].astype(str).str.strip().tolist(),
            "market": [value[:2] for value in normalized],
        })
        result = result.loc[result["name"] != ""]
        return (
            result.drop_duplicates(subset=["market", "code"])
            .sort_values(["market", "code"])
            .reset_index(drop=True)
        )

    def get_daily_history(
        self,
        code,
        start_date="20200101",
        end_date=None,
        adjust="qfq",
    ):
        """获取沪深股票日线；adjust 支持 qfq、hfq、none。"""
        provider_code = self._normalize_provider_code(code)
        start = self._normalize_date(start_date, "start_date")
        end = (
            datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            if end_date is None
            else self._normalize_date(end_date, "end_date")
        )
        if start > end:
            raise ValueError("开始日期不能晚于结束日期")
        if adjust not in {"qfq", "hfq", "none"}:
            raise ValueError("adjust 仅支持 qfq、hfq、none")

        with BaostockProvider() as provider:
            frame = provider.get_daily_history(
                provider_code,
                start,
                end,
                adjust_type=adjust,
            )

        if frame is None or frame.empty:
            raise ValueError(
                f"{provider_code} 没有返回历史行情"
            )

        required = [
            "trade_date", "open", "high", "low",
            "close", "volume", "amount",
        ]
        missing = set(required) - set(frame.columns)
        if missing:
            raise ValueError(
                f"Baostock 行情缺少字段：{sorted(missing)}"
            )
        return (
            frame[required]
            .sort_values("trade_date")
            .reset_index(drop=True)
        )


# 保留旧实例名称，实际数据源统一使用 Baostock。
data_provider = AShareDataProvider()
