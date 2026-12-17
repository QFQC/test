from dataclasses import dataclass


@dataclass(frozen=True)
class FeeSchedule:
    commission_rate: float = 0.0003
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001

    def calculate(self, side: str, amount: float, market: str = "") -> dict:
        if amount < 0:
            raise ValueError("成交金额不能为负数")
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
