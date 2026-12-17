from abc import ABC, abstractmethod

from ashare.strategies.strategy_models import (
    StrategyResult,
)


class BaseStrategy(ABC):
    name = None
    description = ""
    category = "general"
    default_params = {}

    def __init__(self, **params):
        self.params = dict(self.default_params)
        self.params.update(params)
        self.validate_params()

    def validate_params(self):
        if not self.name:
            raise ValueError("策略必须定义 name")

    @abstractmethod
    def generate_signals(self, context):
        """
        子类实现策略逻辑。

        返回：
            StrategyResult 或 StrategySignal 列表。
        """
        raise NotImplementedError

    def run(self, context):
        result = self.generate_signals(context)

        if isinstance(result, StrategyResult):
            if result.strategy_name != self.name:
                raise ValueError("策略结果名称与策略定义不一致")
            if result.signal_date != context.signal_date:
                raise ValueError("策略结果日期与上下文日期不一致")
            return result

        if isinstance(result, list):
            return StrategyResult(
                strategy_name=self.name,
                signal_date=context.signal_date,
                execute_date=context.execute_date,
                signals=result,
                selected_codes=[
                    item.code for item in result
                    if item.action == "buy"
                ],
            )

        raise TypeError(
            "generate_signals 必须返回 StrategyResult 或 list"
        )
