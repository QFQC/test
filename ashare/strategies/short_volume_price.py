from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_utils import (
    prepare_market_data,
    calculate_market_indicators,
    finite_number,
    make_buy_signal,
    select_top_signals,
)


class VolumePriceResonanceStrategy(BaseStrategy):
    name = "short_volume_price"
    description = "价格动量、均线趋势和成交量共振"
    category = "short_term"

    default_params = {
        "momentum_period": 20,
        "volume_period": 5,
        "min_momentum": 0.03,
        "min_volume_ratio": 1.2,
        "top_n": 20,
    }

    def validate_params(self):
        super().validate_params()

        for key in ("momentum_period", "volume_period", "top_n"):
            value = self.params[key]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{key} 必须是正整数")

    def generate_signals(self, context):
        data = prepare_market_data(context)
        momentum_p = self.params["momentum_period"]
        volume_p = self.params["volume_period"]

        data = calculate_market_indicators(
            data,
            ["ma", "volume_ratio"],
            {
                "ma": {"periods": (20,)},
                "volume_ratio": {"period": volume_p},
            },
        )

        candidates = []

        for code, group in data.groupby("code", sort=False):
            group = group.sort_values("trade_date")
            if len(group) <= max(momentum_p, 20):
                continue

            current = group.iloc[-1]
            close = finite_number(current["close"])
            ma20 = finite_number(current.get("ma_20"))
            volume_ratio = finite_number(
                current.get(f"volume_ratio_{volume_p}")
            )
            old_close = finite_number(
                group["close"].iloc[-momentum_p - 1]
            )

            if None in (close, ma20, volume_ratio, old_close):
                continue
            if old_close <= 0 or ma20 <= 0:
                continue

            momentum = close / old_close - 1

            if (
                momentum < self.params["min_momentum"]
                or close <= ma20
                or volume_ratio < self.params["min_volume_ratio"]
            ):
                continue

            score = momentum * 100 + (volume_ratio - 1) * 10

            candidates.append(
                make_buy_signal(
                    context,
                    code,
                    score,
                    "价格动量为正、收盘价站上MA20且成交量放大",
                    {
                        "momentum": momentum,
                        "ma20": ma20,
                        "volume_ratio": volume_ratio,
                    },
                )
            )

        return select_top_signals(
            context, candidates, self.params["top_n"]
        )
