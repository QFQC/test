from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class FeeSchedule:
    commission_rate: float = 0.0003
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001

    def __post_init__(self):
        for name in (
            "commission_rate",
            "min_commission",
            "stamp_duty_rate",
            "transfer_fee_rate",
        ):
            value = getattr(self, name)
            if not isfinite(float(value)) or value < 0:
                raise ValueError(f"{name} 必须是有限非负数")

    def calculate(self, side: str, amount: float, market: str = "") -> dict:
        if side not in ("buy", "sell"):
            raise ValueError("成交方向必须是 buy 或 sell")
        if not isfinite(float(amount)) or amount < 0:
            raise ValueError("成交金额必须是有限非负数")

        commission = max(amount * self.commission_rate, self.min_commission)
        stamp = amount * self.stamp_duty_rate if side == "sell" else 0.0
        # 过户费按沪深股票成交金额估算；费率由回测配置显式控制。
        transfer = amount * self.transfer_fee_rate
        return {
            "commission": commission,
            "stamp_duty": stamp,
            "transfer_fee": transfer,
            "total": commission + stamp + transfer,
        }
