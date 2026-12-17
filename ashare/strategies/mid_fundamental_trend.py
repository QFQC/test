import pandas as pd

from ashare.analysis.factor_service import calculate_factors
from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_utils import (
    prepare_market_data,
    calculate_market_indicators,
    latest_rows,
    get_factor_snapshot,
    finite_number,
    make_buy_signal,
    select_top_signals,
)


class FundamentalTrendStrategy(BaseStrategy):
    name = "mid_fundamental_trend"
    description = "盈利能力、成长性、估值和价格趋势联合筛选"
    category = "mid_term"

    default_params = {
        "top_n": 30,
        "require_positive_trend": True,
    }

    def validate_params(self):
        super().validate_params()

        if (
            isinstance(self.params["top_n"], bool)
            or not isinstance(self.params["top_n"], int)
            or self.params["top_n"] <= 0
        ):
            raise ValueError("top_n 必须是正整数")

    def generate_signals(self, context):
        market = prepare_market_data(context)

        market = calculate_market_indicators(
            market,
            ["ma"],
            {"ma": {"periods": (20, 60)}},
        )

        latest = latest_rows(market).copy()
        latest["trade_date"] = pd.to_datetime(
            latest["trade_date"]
        )

        fundamentals = get_factor_snapshot(context)

        required = {
            "report_publish_date",
            "roe",
            "profit_growth",
            "revenue_growth",
            "pe_ttm",
        }
        missing = required - set(fundamentals.columns)
        if missing:
            raise ValueError(
                "基本面趋势策略缺少字段："
                f"{sorted(missing)}"
            )

        fundamentals = fundamentals.copy()
        fundamentals["report_publish_date"] = pd.to_datetime(
            fundamentals["report_publish_date"],
            errors="coerce",
        )
        fundamentals["trade_date"] = pd.to_datetime(
            fundamentals["trade_date"],
            errors="coerce",
        )

        if (
            fundamentals["report_publish_date"].isna().any()
            or fundamentals["trade_date"].isna().any()
        ):
            raise ValueError("基本面数据公告日期或交易日期无效")

        # 防止使用信号日之后才公开的财报。
        if (
            fundamentals["report_publish_date"].dt.date
            > fundamentals["trade_date"].dt.date
        ).any():
            raise ValueError("基本面数据存在未来公告，拒绝生成信号")

        scored = calculate_factors(
            fundamentals,
            factors=[
                "roe",
                "profit_growth",
                "revenue_growth",
                "pe_ttm",
            ],
            normalize=True,
        )

        combined = latest.merge(
            scored[
                [
                    "code", "roe", "profit_growth",
                    "revenue_growth", "pe_ttm",
                ]
            ],
            on="code",
            how="inner",
            validate="one_to_one",
        )

        candidates = []

        for _, row in combined.iterrows():
            close = finite_number(row["close"])
            ma20 = finite_number(row["ma_20"])
            ma60 = finite_number(row["ma_60"])
            roe_score = finite_number(row["roe"])
            profit_score = finite_number(row["profit_growth"])
            revenue_score = finite_number(row["revenue_growth"])
            pe_score = finite_number(row["pe_ttm"])

            if None in (
                close, ma20, ma60,
                roe_score, profit_score,
                revenue_score, pe_score,
            ):
                continue

            # 这些因子值是横截面标准化后的分数。
            # 基本面原始阈值需由输入数据另行提供，不能把标准分误当百分比。
            if self.params["require_positive_trend"]:
                if not (close > ma20 > ma60):
                    continue

            score = (
                roe_score * 0.30
                + profit_score * 0.25
                + revenue_score * 0.20
                + pe_score * 0.15
                + ((close / ma20 - 1) * 100) * 0.10
            )

            candidates.append(
                make_buy_signal(
                    context,
                    row["code"],
                    score,
                    "基本面质量、成长和价格趋势综合评分达标",
                    {
                        "close": close,
                        "ma20": ma20,
                        "ma60": ma60,
                        "roe_factor_score": roe_score,
                        "profit_growth_factor_score": profit_score,
                        "revenue_growth_factor_score": revenue_score,
                        "pe_factor_score": pe_score,
                    },
                )
            )

        return select_top_signals(
            context, candidates, self.params["top_n"]
        )


