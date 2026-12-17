from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_utils import (
    prepare_market_data,
    calculate_market_indicators,
    finite_number,
    make_buy_signal,
    select_top_signals,
)


class TrendPullbackStrategy(BaseStrategy):
    name = "short_trend_pullback"
    description = "中期均线向上，回踩短期均线后出现反弹"
    category = "short_term"

    default_params = {
        "short_period": 20,
        "trend_period": 60,
        "pullback_tolerance": 0.02,
        "top_n": 20,
    }

    def validate_params(self):
        super().validate_params()

        for key in ("short_period", "trend_period", "top_n"):
            value = self.params[key]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{key} 必须是正整数")

        if self.params["short_period"] >= self.params["trend_period"]:
            raise ValueError("short_period 必须小于 trend_period")

        tolerance = self.params["pullback_tolerance"]
        if not 0 <= tolerance <= 0.2:
            raise ValueError("pullback_tolerance 必须在 0 到 0.2 之间")

    def generate_signals(self, context):
        data = prepare_market_data(context)
        short_p = self.params["short_period"]
        trend_p = self.params["trend_period"]

        data = calculate_market_indicators(
            data,
            ["ma"],
            {"ma": {"periods": (short_p, trend_p)}},
        )

        candidates = []
        tolerance = self.params["pullback_tolerance"]

        for code, group in data.groupby("code", sort=False):
            group = group.sort_values("trade_date")
            if len(group) < trend_p + 1:
                continue

            current = group.iloc[-1]
            previous = group.iloc[-2]

            close = finite_number(current["close"])
            low = finite_number(current["low"])
            ma_short = finite_number(current[f"ma_{short_p}"])
            ma_trend = finite_number(current[f"ma_{trend_p}"])
            previous_close = finite_number(previous["close"])
            previous_ma = finite_number(previous[f"ma_{short_p}"])

            if None in (
                close, low, ma_short, ma_trend,
                previous_close, previous_ma,
            ):
                continue

            # 趋势过滤：短期均线在长期均线上方，收盘价在长期均线上方。
            if not (ma_short > ma_trend and close > ma_trend):
                continue

            # 当日最低价触及短期均线附近，收盘重新站上短期均线。
            touched = low <= ma_short * (1 + tolerance)
            recovered = close > ma_short and close > previous_close
            previous_not_extended = (
                previous_close <= previous_ma * (1 + tolerance)
            )

            if not (touched and recovered and previous_not_extended):
                continue

            score = (
                (ma_short / ma_trend - 1) * 100
                + (close / ma_short - 1) * 100
            )

            candidates.append(
                make_buy_signal(
                    context,
                    code,
                    score,
                    "中期趋势向上，股价回踩短期均线附近后收盘反弹",
                    {
                        "close": close,
                        "low": low,
                        "ma_short": ma_short,
                        "ma_trend": ma_trend,
                    },
                )
            )

        return select_top_signals(
            context, candidates, self.params["top_n"]
        )
