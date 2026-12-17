import numpy as np
import pandas as pd

from ashare.analysis.factor_registry import register_factor


FUNDAMENTAL_COLUMNS = {
    "valuation": ("pe_ttm", "pb"),
    "profitability": ("roe",),
    "growth": ("revenue_growth", "profit_growth"),
    "leverage": ("debt_ratio",),
}


def _prepare_fundamental_data(data):
    if not isinstance(data, pd.DataFrame):
        raise TypeError("基本面数据必须是 DataFrame")

    required = {
        "code",
        "trade_date",
        "report_publish_date",
    }

    missing = required - set(data.columns)
    if missing:
        raise ValueError(
            f"基本面数据缺少必要字段：{sorted(missing)}"
        )

    df = data.copy()

    if not df["code"].map(lambda value: isinstance(value, str)).all():
        raise ValueError("基本面数据 code 必须是字符串")
    df["code"] = df["code"].str.strip()
    if df["code"].eq("").any():
        raise ValueError("基本面数据 code 存在空值")

    for column in ("trade_date", "report_publish_date"):
        numeric_values = df[column].map(
            lambda value: isinstance(value, (bool, int, float, np.number))
        )
        if numeric_values.any():
            raise ValueError(
                f"基本面数据 {column} 必须是明确的日期或日期时间，不能使用数值时间戳"
            )

    df["trade_date"] = pd.to_datetime(
        df["trade_date"], errors="coerce"
    )
    df["report_publish_date"] = pd.to_datetime(
        df["report_publish_date"], errors="coerce"
    )

    if df["trade_date"].isna().any():
        raise ValueError("基本面数据 trade_date 存在无效日期")

    if df["report_publish_date"].isna().any():
        raise ValueError("基本面数据公告日期存在空值或无效日期")

    # 回测信号在 T 日收盘生成；只有日期、没有公告时刻时，
    # T 日发布的公告无法证明在收盘前可用，因此必须早于因子交易日。
    future = df["report_publish_date"] >= df["trade_date"]
    if future.any():
        raise ValueError(
            "发现公告日期不早于因子交易日的基本面数据，无法确认收盘前可用，存在未来函数风险"
        )

    return df


def _numeric_column(data, column):
    if column not in data.columns:
        raise ValueError(f"基本面数据缺少字段：{column}")

    return pd.to_numeric(data[column], errors="coerce")


@register_factor(
    "pe_ttm",
    category="valuation",
    direction=-1,
    description="市盈率 TTM，较低估值方向为正",
    requires=("pe_ttm", "report_publish_date"),
)
def pe_ttm(data):
    df = _prepare_fundamental_data(data)
    value = _numeric_column(df, "pe_ttm")

    # 非正 PE 不作为常规估值排序输入。
    value = value.where(value > 0)
    return value.rename("pe_ttm")


@register_factor(
    "pb",
    category="valuation",
    direction=-1,
    description="市净率，较低估值方向为正",
    requires=("pb", "report_publish_date"),
)
def pb(data):
    df = _prepare_fundamental_data(data)
    value = _numeric_column(df, "pb")
    return value.where(value > 0).rename("pb")


@register_factor(
    "roe",
    category="profitability",
    direction=1,
    description="净资产收益率，越高越有利",
    requires=("roe", "report_publish_date"),
)
def roe(data):
    df = _prepare_fundamental_data(data)
    return _numeric_column(df, "roe").rename("roe")


@register_factor(
    "revenue_growth",
    category="growth",
    direction=1,
    description="营业收入同比增长率",
    requires=("revenue_growth", "report_publish_date"),
)
def revenue_growth(data):
    df = _prepare_fundamental_data(data)
    return _numeric_column(
        df, "revenue_growth"
    ).rename("revenue_growth")


@register_factor(
    "profit_growth",
    category="growth",
    direction=1,
    description="归母净利润同比增长率",
    requires=("profit_growth", "report_publish_date"),
)
def profit_growth(data):
    df = _prepare_fundamental_data(data)
    return _numeric_column(
        df, "profit_growth"
    ).rename("profit_growth")


@register_factor(
    "debt_ratio",
    category="leverage",
    direction=-1,
    description="资产负债率，较低杠杆方向为正",
    requires=("debt_ratio", "report_publish_date"),
)
def debt_ratio(data):
    df = _prepare_fundamental_data(data)
    value = _numeric_column(df, "debt_ratio")
    return value.rename("debt_ratio")
