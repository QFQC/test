"""Portfolio position sizing with explicit finite-value and exposure validation."""
from __future__ import annotations

import math
from decimal import Decimal


def _finite_number(value, name, *, minimum=None, maximum=None, strict_minimum=False):
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是有限数值")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} 必须是有限数值") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数值")
    if minimum is not None and (number <= minimum if strict_minimum else number < minimum):
        op = "大于" if strict_minimum else "不小于"
        raise ValueError(f"{name} 必须{op} {minimum}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{name} 不能大于 {maximum}")
    return number


def target_quantities(
    signals, equity, prices, cash, max_position=0.95,
    max_single_weight=0.10, lot_size=100, *,
    sizing_mode="equal_weight", volatility_by_code=None,
    risk_budget_per_position=0.03, industry_by_code=None,
    current_industry_exposure=None, max_industry_weight=1.0,
    current_portfolio_exposure=0.0,
):
    """Create lot-rounded buy quantities under stock, portfolio and industry caps.

    risk_budget uses target annualized volatility budget / estimated annualized
    volatility. Missing or zero volatility falls back to equal weight.
    """
    if sizing_mode not in ("equal_weight", "risk_budget"):
        raise ValueError("sizing_mode 仅支持 equal_weight/risk_budget")
    equity = _finite_number(equity, "equity", minimum=0, strict_minimum=True)
    cash = _finite_number(cash, "cash", minimum=0)
    max_position = _finite_number(max_position, "max_position", minimum=0,
                                  maximum=1, strict_minimum=True)
    max_single_weight = _finite_number(max_single_weight, "max_single_weight",
                                       minimum=0, maximum=1, strict_minimum=True)
    if max_single_weight > max_position:
        raise ValueError("max_single_weight 不能大于 max_position")
    max_industry_weight = _finite_number(
        max_industry_weight, "max_industry_weight", minimum=0,
        maximum=1, strict_minimum=True,
    )
    current_portfolio_exposure = _finite_number(
        current_portfolio_exposure, "current_portfolio_exposure", minimum=0,
    )
    risk_budget_per_position = _finite_number(
        risk_budget_per_position, "risk_budget_per_position",
        minimum=0, maximum=1, strict_minimum=True,
    )
    if (isinstance(lot_size, bool) or not isinstance(lot_size, int)
            or lot_size <= 0):
        raise ValueError("lot_size 必须是正整数")
    if not isinstance(prices, dict):
        raise ValueError("prices 必须是字典")
    volatility_by_code = volatility_by_code or {}
    industry_by_code = industry_by_code or {}
    current_industry_exposure = dict(current_industry_exposure or {})
    for industry, exposure in current_industry_exposure.items():
        _finite_number(exposure, f"行业 {industry} 当前暴露", minimum=0)

    buys = [signal for signal in signals if signal.action == "buy"]
    if not buys:
        return {}
    codes = [str(signal.code).strip() for signal in buys]
    if any(not code for code in codes):
        raise ValueError("买入信号证券代码不能为空")
    if len(codes) != len(set(codes)):
        raise ValueError("买入信号存在重复证券代码，拒绝覆盖目标权重")

    max_single_weight_decimal = Decimal(str(max_single_weight))
    equal_weight = min(
        max_single_weight_decimal,
        Decimal(str(max_position)) / Decimal(len(buys)),
    )
    risk_budget_decimal = Decimal(str(risk_budget_per_position))
    raw_weights = {}
    for signal in buys:
        code = str(signal.code).strip()
        if sizing_mode == "risk_budget":
            volatility = volatility_by_code.get(code)
            if volatility is None:
                weight = equal_weight
            else:
                volatility = _finite_number(
                    volatility, f"{code} 年化波动率", minimum=0,
                )
                weight = (
                    equal_weight if volatility == 0
                    else risk_budget_decimal / Decimal(str(volatility))
                )
        else:
            raw_weight = (
                signal.target_weight
                if signal.target_weight is not None else equal_weight
            )
            if isinstance(raw_weight, Decimal):
                weight = raw_weight
            else:
                weight = Decimal(str(_finite_number(
                    raw_weight, f"{code} 目标权重", minimum=0,
                )))
        if not weight.is_finite() or weight < 0:
            raise ValueError(f"{code} 目标权重必须是有限非负数")
        raw_weights[code] = min(weight, max_single_weight_decimal)

    available_portfolio_weight = max(
        Decimal("0"),
        Decimal(str(max_position)) - Decimal(str(current_portfolio_exposure)),
    )
    total = sum(raw_weights.values(), Decimal("0"))
    if available_portfolio_weight <= 0 or total <= 0:
        return {}
    if total > available_portfolio_weight:
        raw_weights = {
            code: weight * available_portfolio_weight / total
            for code, weight in raw_weights.items()
        }

    result = {}
    equity_decimal = Decimal(str(equity))
    remaining_cash = Decimal(str(cash))
    max_industry_weight_decimal = Decimal(str(max_industry_weight))
    industry_exposure = {
        industry: Decimal(str(exposure))
        for industry, exposure in current_industry_exposure.items()
    }
    for code, weight in sorted(raw_weights.items()):
        raw_price = prices.get(code)
        if raw_price is None:
            continue
        price = _finite_number(raw_price, f"{code} 价格", minimum=0,
                               strict_minimum=True)
        price_decimal = Decimal(str(price))
        industry = industry_by_code.get(code, "未分类")
        sector_used = industry_exposure.get(industry, Decimal("0"))
        sector_room = max(
            Decimal("0"), max_industry_weight_decimal - sector_used
        )
        budget = min(
            equity_decimal * weight,
            remaining_cash,
            equity_decimal * sector_room,
        )
        lot_cost = price_decimal * lot_size
        lots = int((budget / lot_cost).to_integral_value(rounding="ROUND_FLOOR"))
        quantity = lots * lot_size
        if quantity > 2**63 - 1:
            raise ValueError(f"{code} 可买数量超出整数存储范围")
        if quantity <= 0:
            continue
        amount = Decimal(quantity) * price_decimal
        if amount > budget:
            raise ArithmeticError(f"{code} 手数舍入后超过预算")
        result[code] = quantity
        remaining_cash -= amount
        industry_exposure[industry] = sector_used + amount / equity_decimal
    return result
