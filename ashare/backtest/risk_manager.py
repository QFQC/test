"""Close-based portfolio risk exits. Signals are scheduled for next session."""
from dataclasses import dataclass


@dataclass
class RiskPolicy:
    stop_loss_pct: float | None = 0.08
    take_profit_pct: float | None = None
    trailing_stop_pct: float | None = None
    max_holding_days: int | None = None

    def __post_init__(self):
        for name in ("stop_loss_pct", "take_profit_pct", "trailing_stop_pct"):
            value = getattr(self, name)
            if value is not None and not 0 < value < 1:
                raise ValueError(f"{name} 必须在 (0, 1) 范围内")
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

        value = float(scale)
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
        holding_sessions = holding_sessions or {}
        for code, pos in positions.items():
            price = close_prices.get(code)
            if price is None or price <= 0 or pos.average_cost <= 0:
                continue

            high = max(self.high_watermarks.get(code, pos.average_cost), price)
            self.high_watermarks[code] = high
            ret = price / pos.average_cost - 1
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

        held_codes = set(positions)
        for code in list(self.high_watermarks):
            if code not in held_codes:
                self.high_watermarks.pop(code, None)
        return exits
