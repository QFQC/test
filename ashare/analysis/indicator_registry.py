class IndicatorRegistry:
    """技术指标注册与查询。"""

    def __init__(self):
        self._indicators = {}

    def register(self, name, function=None, aliases=None):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("指标名称不能为空")

        def decorator(func):
            keys = [name, *(aliases or [])]

            for key in keys:
                normalized = key.strip().lower()
                if not normalized:
                    raise ValueError("指标别名不能为空")
                if normalized in self._indicators:
                    raise ValueError(f"指标已注册：{normalized}")

            for key in keys:
                self._indicators[key.strip().lower()] = func

            return func

        if function is not None:
            return decorator(function)

        return decorator

    def get(self, name):
        key = str(name).strip().lower()
        if key not in self._indicators:
            raise KeyError(f"未注册的技术指标：{name}")
        return self._indicators[key]

    def calculate(self, name, data, **params):
        function = self.get(name)
        return function(data, **params)

    def list_indicators(self):
        return sorted(self._indicators.keys())

    def contains(self, name):
        return str(name).strip().lower() in self._indicators


indicator_registry = IndicatorRegistry()


def register_indicator(name, aliases=None):
    return indicator_registry.register(
        name,
        aliases=aliases,
    )
