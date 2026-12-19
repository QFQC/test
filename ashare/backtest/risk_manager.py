"""Close-based portfolio risk exits. Signals are scheduled for next session."""
from dataclasses import dataclass
from math import isfinite
from numbers import Real


@dataclass
class RiskPolicy:
    stop_loss_pct: float | None = 0.08
    take_profit_pct: float | None = None
    trailing_stop_pct: float | None = None
    max_holding_days: int | None = None

    def __post_init__(self):
        for name in ("stop_loss_pct", "take_profit_pct", "trailing_stop_pct"):
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool):
                raise ValueError(f"{name} 必须是 (0, 1) 内的有限数值")
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{name} 必须是 (0, 1) 内的有限数值") from exc
            if not isfinite(number) or not 0 < number < 1:
                raise ValueError(f"{name} 必须是 (0, 1) 内的有限数值")
            setattr(self, name, number)
        if self.max_holding_days is not None and (
            not isinstance(self.max_holding_days, int)
            or isinstance(self.max_holding_days, bool)
            or self.max_holding_days <= 0
        ):
            raise ValueError("max_holding_days 必须是正整数")


class RiskManager:
    def __init__(self, policy: RiskPolicy):
        self.policy = policy
        self.high_watermarks = {}

    def adjust_price_scale(self, code, scale):
        """Rescale a trailing high-water mark after a share-count adjustment."""
        from math import isfinite

        if isinstance(scale, bool) or not isinstance(scale, Real):
            raise ValueError("证券代码和价格缩放比例必须有效")
        try:
            value = float(scale)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("证券代码和价格缩放比例必须有效") from exc
        if not str(code).strip() or not isfinite(value) or value <= 0:
            raise ValueError("证券代码和价格缩放比例必须有效")
        if code in self.high_watermarks:
            adjusted = self.high_watermarks[code] * value
            if not isfinite(adjusted) or adjusted <= 0:
                raise ValueError("调整后的风控高水位必须是有限正数")
            self.high_watermarks[code] = adjusted

    def evaluate_close(self, positions, close_prices, trade_date,
                       holding_sessions=None):
        """
        Return {code: reason} exits after today's close.
        holding_sessions maps code to elapsed exchange sessions since acquisition.
        Orders are not filled at today's close; caller schedules next-session orders.
        """
        exits = {}
        pending_watermarks = {}
        holding_sessions = holding_sessions or {}
        for code, pos in positions.items():
            price = close_prices.get(code)
            if price is None:
                continue
            if (isinstance(price, bool) or not isinstance(price, Real)
                    or isinstance(pos.average_cost, bool)
                    or not isinstance(pos.average_cost, Real)):
                raise ValueError(f"{code} 风控收盘价/持仓成本必须是有限正数")
            price = float(price)
            average_cost = float(pos.average_cost)
            if (not isfinite(price) or not isfinite(average_cost)
                    or price <= 0 or average_cost <= 0):
                raise ValueError(f"{code} 风控收盘价/持仓成本必须是有限正数")
            held = holding_sessions.get(code, 0)
            if (isinstance(held, bool) or not isinstance(held, int) or held < 0):
                raise ValueError(f"{code} 持有交易日数必须是非负整数")

            previous_high = self.high_watermarks.get(code, average_cost)
            if (isinstance(previous_high, bool) or not isinstance(previous_high, Real)
                    or not isfinite(float(previous_high)) or float(previous_high) <= 0):
                raise ValueError(f"{code} 风控高水位必须是有限正数")
            high = max(float(previous_high), price)
            ratio = price / average_cost
            if not isfinite(ratio):
                raise ValueError(f"{code} 风控收益率计算超出有限数值范围")
            pending_watermarks[code] = high
            ret = ratio - 1
            reason = None

            if self.policy.stop_loss_pct is not None and ret <= -self.policy.stop_loss_pct:
                reason = "stop_loss"
            elif self.policy.take_profit_pct is not None and ret >= self.policy.take_profit_pct:
                reason = "take_profit"
            elif (
                self.policy.trailing_stop_pct is not None
                and price <= high * (1 - self.policy.trailing_stop_pct)
            ):
                reason = "trailing_stop"
            elif (
                self.policy.max_holding_days is not None
                and holding_sessions.get(code, 0) >= self.policy.max_holding_days
            ):
                reason = "max_holding_days"

            if reason:
                exits[code] = reason

        # Commit state only after every supplied position has passed validation;
        # one corrupt later row must not leave earlier watermarks partially advanced.
        self.high_watermarks.update(pending_watermarks)
        held_codes = set(positions)
        for code in list(self.high_watermarks):
            if code not in held_codes:
                self.high_watermarks.pop(code, None)
        return exits
