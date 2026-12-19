import numpy as np
import pandas as pd
from numbers import Real


def _validate_fraction(value, name):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, Real)
        or not np.isfinite(value)
        or not 0 < value <= 1
    ):
        raise ValueError(f"{name} 必须是 (0, 1] 内的有限数值")
    return float(value)


def _validate_codes(codes):
    result = list(dict.fromkeys(codes))

    if any(not isinstance(code, str) or not code.strip()
           for code in result):
        raise ValueError("股票代码必须是非空字符串")

    return result


def equal_weight(
    codes,
    max_position=1.0,
    max_single_weight=0.10,
):
    """
    等权分配目标权重。

    max_position: 总仓位上限。
    max_single_weight: 单只股票权重上限。
    """
    codes = _validate_codes(codes)

    if not codes:
        return {}

    max_position = _validate_fraction(max_position, "max_position")
    max_single_weight = _validate_fraction(max_single_weight, "max_single_weight")

    weight = min(
        max_position / len(codes),
        max_single_weight,
    )

    return {code: weight for code in codes}


def inverse_volatility_weight(
    volatility,
    max_position=1.0,
    max_single_weight=0.10,
):
    """
    根据波动率倒数分配目标权重。

    volatility:
        {股票代码: 波动率数值}
    """
    if not isinstance(volatility, dict):
        raise TypeError("volatility 必须是字典")

    max_position = _validate_fraction(max_position, "max_position")
    max_single_weight = _validate_fraction(max_single_weight, "max_single_weight")

    inverse = {}

    for code, value in volatility.items():
        if isinstance(value, bool):
            continue

        try:
            value = float(value)
        except (TypeError, ValueError):
            continue

        if np.isfinite(value) and value > 0:
            inverse[code] = 1.0 / value

    if not inverse:
        return {}

    total = sum(inverse.values())

    weights = {
        code: value / total * max_position
        for code, value in inverse.items()
    }

    # 迭代封顶并重新分配剩余权重，避免单只股票超限。
    remaining = set(weights)
    final = {code: 0.0 for code in weights}
    budget = max_position

    while remaining and budget > 1e-12:
        denominator = sum(inverse[code] for code in remaining)

        if denominator <= 0:
            break

        proposed = {
            code: budget * inverse[code] / denominator
            for code in remaining
        }

        capped = [
            code for code, weight in proposed.items()
            if weight > max_single_weight
        ]

        if not capped:
            for code, weight in proposed.items():
                final[code] += weight
            break

        for code in capped:
            final[code] += max_single_weight
            budget -= max_single_weight
            remaining.remove(code)

        if budget <= 0:
            break

    return {
        code: weight
        for code, weight in final.items()
        if weight > 0
    }


def normalize_target_weights(weights, max_position=1.0):
    """校验并按总仓位上限缩放目标权重。"""
    if not isinstance(weights, dict):
        raise TypeError("weights 必须是字典")

    max_position = _validate_fraction(max_position, "max_position")

    cleaned = {}

    for code, weight in weights.items():
        if isinstance(weight, bool):
            raise ValueError(f"{code} 权重无效")

        weight = float(weight)

        if not np.isfinite(weight) or weight < 0:
            raise ValueError(f"{code} 权重必须是有限非负数")

        if weight > 0:
            cleaned[code] = weight

    total = sum(cleaned.values())

    if total > max_position:
        scale = max_position / total
        cleaned = {
            code: weight * scale
            for code, weight in cleaned.items()
        }

    return cleaned
