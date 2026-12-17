from dataclasses import dataclass, field
from typing import Callable


@dataclass(frozen=True)
class FactorDefinition:
    name: str
    category: str
    direction: int
    description: str = ""
    requires: tuple = field(default_factory=tuple)

    def __post_init__(self):
        if not self.name or not self.name.strip():
            raise ValueError("因子名称不能为空")

        if self.direction not in (-1, 1):
            raise ValueError("因子 direction 必须为 1 或 -1")

        if not self.category:
            raise ValueError("因子类别不能为空")


@dataclass
class FactorResult:
    raw: object
    metadata: dict = field(default_factory=dict)


class Factor:
    """因子统一接口。"""

    definition: FactorDefinition

    def __init__(self, function: Callable):
        self.function = function

    def calculate(self, data, **params):
        return self.function(data, **params)

    def __call__(self, data, **params):
        return self.calculate(data, **params)
