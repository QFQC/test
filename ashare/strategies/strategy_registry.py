from ashare.strategies.strategy_base import BaseStrategy


class StrategyRegistry:
    def __init__(self):
        self._strategies = {}

    def register(self, strategy_class=None):
        def decorator(cls):
            if not issubclass(cls, BaseStrategy):
                raise TypeError(
                    "注册的策略必须继承 BaseStrategy"
                )

            name = cls.name
            if not name:
                raise ValueError("策略 name 不能为空")

            key = name.strip().lower()

            if key in self._strategies:
                raise ValueError(f"策略已注册：{key}")

            self._strategies[key] = cls
            return cls

        if strategy_class is not None:
            return decorator(strategy_class)

        return decorator

    def get_class(self, name):
        key = str(name).strip().lower()

        if key not in self._strategies:
            raise KeyError(f"未注册的策略：{name}")

        return self._strategies[key]

    def get(self, name):
        """Return the registered strategy class for read-only registry inspection."""
        return self.get_class(name)

    def create(self, name, **params):
        return self.get_class(name)(**params)

    def contains(self, name):
        return str(name).strip().lower() in self._strategies

    def list_strategies(self, category=None):
        result = []

        for name, cls in self._strategies.items():
            if category and cls.category != category:
                continue

            result.append({
                "name": name,
                "description": cls.description,
                "category": cls.category,
                "default_params": dict(cls.default_params),
            })

        return result


strategy_registry = StrategyRegistry()


def register_strategy(cls):
    return strategy_registry.register(cls)
