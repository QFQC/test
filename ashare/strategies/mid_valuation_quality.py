import pandas as pd

from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_registry import register_strategy
from ashare.strategies.strategy_utils import (
    prepare_market_data,
    calculate_market_indicators,
    latest_rows,
    finite_number,
    make_buy_signal,
    select_top_signals,
)


@register_strategy
class ValuationQualityStrategy(BaseStrategy):
    """Point-in-time valuation plus price-trend strategy; no external factor CSV."""

    name = "mid_valuation_quality"
    description = "使用历史 PE/PB/ST 快照与中期价格趋势进行估值质量选股"
    category = "mid_term"

    default_params = {
        "top_n": 30,
        "require_positive_trend": True,
        "min_amount": 0.0,
    }

    def validate_params(self):
        super().validate_params()
        top_n = self.params["top_n"]
        if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n <= 0:
            raise ValueError("top_n 必须是正整数")
        min_amount = finite_number(self.params["min_amount"])
        if min_amount is None or min_amount < 0:
            raise ValueError("min_amount 必须是非负有限数值")

    def generate_signals(self, context):
        market = prepare_market_data(context)
        required = {"pe_ttm", "pb_mrq", "is_st", "tradestatus"}
        missing = required - set(market.columns)
        if missing:
            raise ValueError(
                "估值质量策略需要点时估值/ST/交易状态快照；"
                f"缺少字段：{sorted(missing)}"
            )

        market = calculate_market_indicators(
            market,
            ["ma"],
            {"ma": {"periods": (20, 60)}},
        )
        latest = latest_rows(market).copy()
        latest = latest[
            pd.to_datetime(latest["trade_date"]).dt.date == context.signal_date
        ].copy()
        if latest.empty:
            raise ValueError(
                "信号日期没有最新交易日行情；拒绝使用过期行情生成估值策略信号"
            )
        if (
            latest["pe_ttm"].notna().sum() == 0
            or latest["pb_mrq"].notna().sum() == 0
            or latest["is_st"].notna().sum() == 0
        ):
            raise ValueError(
                "当前信号日没有可用的点时估值/ST快照；"
                "请先执行历史估值快照回填或完成当日市场刷新"
            )
        for column in (
            "pe_ttm", "pb_mrq", "is_st", "tradestatus",
            "close", "ma_20", "ma_60", "amount",
        ):
            if column in latest.columns:
                latest[column] = pd.to_numeric(
                    latest[column], errors="coerce"
                )

        latest = latest[
            latest["pe_ttm"].gt(0)
            & latest["pb_mrq"].gt(0)
            & latest["is_st"].eq(0)
            & latest["tradestatus"].eq(1)
        ].copy()
        if latest.empty:
            return []

        if self.params["min_amount"] > 0:
            latest = latest[
                latest["amount"].ge(self.params["min_amount"])
            ].copy()
        if latest.empty:
            return []

        latest["trend_strength"] = latest["close"] / latest["ma_60"] - 1
        if self.params["require_positive_trend"]:
            latest = latest[
                latest["close"].gt(latest["ma_20"])
                & latest["ma_20"].gt(latest["ma_60"])
            ].copy()
        if latest.empty:
            return []

        # Lower positive valuation ratios rank higher; stronger medium-term
        # trend ranks higher. Percentile ranks are cross-sectional per signal day.
        latest["pe_score"] = latest["pe_ttm"].rank(
            ascending=False, method="average", pct=True
        )
        latest["pb_score"] = latest["pb_mrq"].rank(
            ascending=False, method="average", pct=True
        )
        latest["trend_score"] = latest["trend_strength"].rank(
            ascending=True, method="average", pct=True
        )
        latest["score"] = (
            latest["pe_score"] * 0.35
            + latest["pb_score"] * 0.35
            + latest["trend_score"] * 0.30
        )

        candidates = [
            make_buy_signal(
                context,
                row["code"],
                row["score"],
                "点时估值较优、非 ST 且中期趋势向上",
                {
                    "pe_ttm": finite_number(row["pe_ttm"]),
                    "pb_mrq": finite_number(row["pb_mrq"]),
                    "trend_strength": finite_number(row["trend_strength"]),
                    "pe_score": finite_number(row["pe_score"]),
                    "pb_score": finite_number(row["pb_score"]),
                    "trend_score": finite_number(row["trend_score"]),
                },
            )
            for _, row in latest.iterrows()
        ]
        return select_top_signals(
            context, candidates, self.params["top_n"]
        )
