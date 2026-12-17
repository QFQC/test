from ashare.analysis.factor_base import (
    Factor,
    FactorDefinition,
)


class FactorRegistry:
    """因子注册、查询和计算。"""

    def __init__(self):
        self._factors = {}

    def register(
        self,
        name,
        category,
        direction=1,
        description="",
        requires=(),
        aliases=None,
    ):
        definition = FactorDefinition(
            name=name,
            category=category,
            direction=direction,
            description=description,
            requires=tuple(requires),
        )

        def decorator(function):
            factor = Factor(function)

            keys = [name, *(aliases or [])]
            normalized_keys = [str(key).strip().lower() for key in keys]

            if any(not key for key in normalized_keys):
                raise ValueError("因子名称或别名不能为空")

            if len(set(normalized_keys)) != len(normalized_keys):
                raise ValueError("因子名称与别名重复")

            for key in normalized_keys:
                if key in self._factors:
                    raise ValueError(f"因子已注册：{key}")

            factor.definition = definition

            for key in normalized_keys:
                self._factors[key] = factor

            return function

        return decorator

    def get(self, name):
        key = str(name).strip().lower()
        if key not in self._factors:
            raise KeyError(f"未注册的因子：{name}")
        return self._factors[key]

    def calculate(self, name, data, **params):
        return self.get(name).calculate(data, **params)

    def contains(self, name):
        return str(name).strip().lower() in self._factors

    def definitions(self):
        result = {}
        for key, factor in self._factors.items():
            result[key] = factor.definition
        return result

    def list_factors(self, category=None):
        names = []
        for name, factor in self._factors.items():
            if category and factor.definition.category != category:
                continue
            names.append(name)
        return sorted(names)


factor_registry = FactorRegistry()


def register_factor(
    name,
    category,
    direction=1,
    description="",
    requires=(),
    aliases=None,
):
    return factor_registry.register(
        name=name,
        category=category,
        direction=direction,
        description=description,
        requires=requires,
        aliases=aliases,
    )
