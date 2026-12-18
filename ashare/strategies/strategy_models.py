from dataclasses import dataclass, field
from datetime import date
from math import isfinite
from numbers import Real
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
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("signal code 必须是非空字符串")

        if not isinstance(self.action, str) or self.action not in ("buy", "sell", "hold"):
            raise ValueError(
                "action 只能是 buy、sell 或 hold"
            )

        if isinstance(self.score, bool) or not isinstance(self.score, (Real, str)):
            raise ValueError("score 必须是有限数值")
        try:
            score = float(self.score.strip()) if isinstance(self.score, str) else float(self.score)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("score 必须是有限数值") from exc
        if not isfinite(score):
            raise ValueError("score 必须是有限数值")
        self.score = score

        if type(self.signal_date) is not date:
            raise ValueError("signal_date 必须是纯日期")
        if self.execute_date is not None and type(self.execute_date) is not date:
            raise ValueError("execute_date 必须是纯日期或 None")
        if not isinstance(self.reason, str):
            raise ValueError("reason 必须是字符串")
        if self.target_weight is not None:
            if isinstance(self.target_weight, bool) or not isinstance(self.target_weight, (Real, str)):
                raise ValueError("target_weight 必须是 [0, 1] 内的有限数值")
            try:
                target_weight = (
                    float(self.target_weight.strip())
                    if isinstance(self.target_weight, str)
                    else float(self.target_weight)
                )
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("target_weight 必须是 [0, 1] 内的有限数值") from exc
            if not isfinite(target_weight) or not 0 <= target_weight <= 1:
                raise ValueError("target_weight 必须是 [0, 1] 内的有限数值")
            self.target_weight = target_weight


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
