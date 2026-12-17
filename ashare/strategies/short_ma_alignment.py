from ashare.strategies.strategy_base import BaseStrategy
from ashare.strategies.strategy_utils import (
    prepare_market_data,
    calculate_market_indicators,
    latest_rows,
    finite_number,
    make_buy_signal,
    select_top_signals,
)


class MovingAverageAlignmentStrategy(BaseStrategy):
    name = "short_ma_alignment"
    description = "短中长期均线多头排列选股"
    category = "short_term"

    default_params = {
        "short_period": 5,
        "middle_period": 20,
        "long_period": 60,
        "top_n": 20,
    }

    def validate_params(self):
        super().validate_params()

        periods = [
            self.params["short_period"],
            self.params["middle_period"],
            self.params["long_period"],
        ]
        if any(
            isinstance(x, bool) or not isinstance(x, int) or x <= 0
            for x in periods
        ):
            raise ValueError("均线周期必须是正整数")
        if not periods[0] < periods[1] < periods[2]:
            raise ValueError("均线周期必须满足短期 < 中期 < 长期")

    def generate_signals(self, context):
        data = prepare_market_data(context)
        short_p = self.params["short_period"]
        middle_p = self.params["middle_period"]
        long_p = self.params["long_period"]

        data = calculate_market_indicators(
            data,
            ["ma"],
            {
                "ma": {
                    "periods": (short_p, middle_p, long_p)
                }
            },
        )

        candidates = []

        for code, group in data.groupby("code", sort=False):
            current = group.iloc[-1]
            close = finite_number(current["close"])
            ma_short = finite_number(current[f"ma_{short_p}"])
            ma_middle = finite_number(current[f"ma_{middle_p}"])
            ma_long = finite_number(current[f"ma_{long_p}"])

            if None in (close, ma_short, ma_middle, ma_long):
                continue

            if not (
                close > ma_short > ma_middle > ma_long
            ):
                continue

            score = (
                (close / ma_short - 1)
                + (ma_short / ma_middle - 1)
                + (ma_middle / ma_long - 1)
            ) * 100

            candidates.append(
                make_buy_signal(
                    context,
                    code,
                    score,
                    "收盘价位于短期均线上方，均线呈多头排列",
                    {
                        "close": close,
                        "ma_short": ma_short,
                        "ma_middle": ma_middle,
                        "ma_long": ma_long,
                    },
                )
            )

        return select_top_signals(
            context, candidates, self.params["top_n"]
        )
