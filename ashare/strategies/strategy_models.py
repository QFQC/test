from dataclasses import dataclass, field
from datetime import date
from typing import Optional


@dataclass
class StrategySignal:
    code: str
    signal_date: date
    action: str
    score: float = 0.0
    reason: str = ""
    target_weight: Optional[float] = None
    execute_date: Optional[date] = None
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.code:
            raise ValueError("signal code 不能为空")

        if self.action not in ("buy", "sell", "hold"):
            raise ValueError(
                "action 只能是 buy、sell 或 hold"
            )

        if self.target_weight is not None:
            if not 0 <= self.target_weight <= 1:
                raise ValueError(
                    "target_weight 必须在 0 到 1 之间"
                )


@dataclass
class StrategyResult:
    strategy_name: str
    signal_date: date
    execute_date: Optional[date] = None
    signals: list = field(default_factory=list)
    selected_codes: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    @property
    def buy_signals(self):
        return [
            item for item in self.signals
            if item.action == "buy"
        ]

    @property
    def sell_signals(self):
        return [
            item for item in self.signals
            if item.action == "sell"
        ]

    def to_dict(self):
        return {
            "strategy_name": self.strategy_name,
            "signal_date": self.signal_date,
            "execute_date": self.execute_date,
            "selected_codes": list(self.selected_codes),
            "signals": [
                {
                    "code": item.code,
                    "signal_date": item.signal_date,
                    "execute_date": item.execute_date,
                    "action": item.action,
                    "score": item.score,
                    "reason": item.reason,
                    "target_weight": item.target_weight,
                    "metadata": dict(item.metadata),
                }
                for item in self.signals
            ],
            "rejected": list(self.rejected),
            "metadata": dict(self.metadata),
        }
