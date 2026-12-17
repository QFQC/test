from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_utils import (
    prepare_market_data,
    calculate_market_indicators,
    latest_rows,
    finite_number,
    make_buy_signal,
    select_top_signals,
)


class MomentumBreakoutStrategy(BaseStrategy):
    name = "short_momentum_breakout"
    description = "N日价格突破并获得成交量确认"
    category = "short_term"

    default_params = {
        "lookback": 20,
        "volume_period": 5,
        "min_volume_ratio": 1.5,
        "top_n": 20,
        "min_breakout_pct": 0.0,
    }

    def validate_params(self):
        super().validate_params()

        for key in ("lookback", "volume_period", "top_n"):
            value = self.params[key]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{key} 必须是正整数")

        if self.params["min_volume_ratio"] < 0:
            raise ValueError("min_volume_ratio 不能小于 0")

    def generate_signals(self, context):
        data = prepare_market_data(context)
        lookback = self.params["lookback"]
        volume_period = self.params["volume_period"]

        data = calculate_market_indicators(
            data,
            ["volume_ratio"],
            {
                "volume_ratio": {
                    "period": volume_period,
                }
            },
        )

        candidates = []

        for code, group in data.groupby("code", sort=False):
            group = group.sort_values("trade_date")
            if len(group) < lookback + 1:
                continue

            current = group.iloc[-1]
            previous_high = group["high"].iloc[-lookback-1:-1].max()

            close = finite_number(current["close"])
            volume_ratio = finite_number(
                current.get(f"volume_ratio_{volume_period}")
            )
            breakout = finite_number(previous_high)

            if close is None or breakout is None or volume_ratio is None:
                continue
            if breakout <= 0 or close <= breakout:
                continue
            if volume_ratio < self.params["min_volume_ratio"]:
                continue

            breakout_pct = close / breakout - 1
            if breakout_pct < self.params["min_breakout_pct"]:
                continue

            score = breakout_pct * 100 + volume_ratio
            candidates.append(
                make_buy_signal(
                    context,
                    code,
                    score,
                    f"收盘价突破过去{lookback}日最高价，"
                    f"成交量比为{volume_ratio:.2f}",
                    {
                        "breakout_pct": breakout_pct,
                        "previous_high": breakout,
                        "volume_ratio": volume_ratio,
                    },
                )
            )

        return select_top_signals(
            context, candidates, self.params["top_n"]
        )
