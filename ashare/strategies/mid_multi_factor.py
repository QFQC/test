import pandas as pd
import numpy as np
from numbers import Real

from ashare.analysis.factor_service import calculate_composite_score
from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_utils import (
    prepare_market_data,
    get_factor_snapshot,
    finite_number,
    make_buy_signal,
    select_top_signals,
)


class MultiFactorStrategy(BaseStrategy):
    name = "mid_multi_factor"
    description = "结合动量、趋势、盈利、成长和估值的中线多因子选股"
    category = "mid_term"

    default_params = {
        "top_n": 30,
        "min_score": 0.0,
        "min_factor_count": 4,
        "min_factor_coverage": 0.35,
    }

    def validate_params(self):
        super().validate_params()

        for key in ("top_n", "min_factor_count"):
            value = self.params[key]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{key} 必须是正整数")

        coverage = self.params["min_factor_coverage"]
        if (
            isinstance(coverage, (bool, np.bool_))
            or not isinstance(coverage, Real)
            or not np.isfinite(coverage)
            or not 0 <= coverage <= 1
        ):
            raise ValueError("min_factor_coverage 必须是 [0, 1] 内的有限数值")

        min_score = self.params["min_score"]
        if (
            isinstance(min_score, (bool, np.bool_))
            or not isinstance(min_score, Real)
            or not np.isfinite(min_score)
        ):
            raise ValueError("min_score 必须是有限数值")

    def generate_signals(self, context):
        # 只允许对信号日有最新行情的股票生成信号。
        market = prepare_market_data(context)
        fresh_codes = set(
            market.loc[
                pd.to_datetime(market["trade_date"]).dt.date == context.signal_date,
                "code",
            ].tolist()
        )

        factors = get_factor_snapshot(context)
        factors = factors[factors["code"].isin(fresh_codes)].copy()

        if "composite_score" not in factors.columns:
            # 仅当输入包含完整原始因子字段时，才现场计算综合分。
            factors = calculate_composite_score(
                factors,
                profile="mid_term",
            )

        required = {
            "composite_score",
            "factor_count",
            "factor_coverage",
        }
        missing = required - set(factors.columns)
        if missing:
            raise ValueError(
                f"多因子数据缺少评分字段：{sorted(missing)}"
            )

        candidates = []

        for _, row in factors.iterrows():
            score = finite_number(row["composite_score"])
            count = finite_number(row["factor_count"])
            coverage = finite_number(row["factor_coverage"])

            if None in (score, count, coverage):
                continue
            if count < self.params["min_factor_count"]:
                continue
            if coverage < self.params["min_factor_coverage"]:
                continue
            if score < self.params["min_score"]:
                continue

            candidates.append(
                make_buy_signal(
                    context,
                    row["code"],
                    score,
                    "中线多因子综合评分达到选股条件",
                    {
                        "factor_count": int(count),
                        "factor_coverage": coverage,
                        "score_rank": finite_number(
                            row.get("score_rank")
                        ),
                    },
                )
            )

        return select_top_signals(
            context,
            candidates,
            self.params["top_n"],
            self.params["min_score"],
        )
