"""Portfolio position sizing with explicit finite-value and exposure validation."""
from __future__ import annotations

import math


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

    equal = min(max_single_weight, max_position / len(buys))
    raw_weights = {}
    for signal in buys:
        code = str(signal.code).strip()
        if sizing_mode == "risk_budget":
            volatility = volatility_by_code.get(code)
            if volatility is None:
                weight = equal
            else:
                volatility = _finite_number(
                    volatility, f"{code} 年化波动率", minimum=0,
                )
                weight = (
                    equal if volatility == 0
                    else risk_budget_per_position / volatility
                )
        else:
            weight = signal.target_weight if signal.target_weight is not None else equal
        weight = _finite_number(weight, f"{code} 目标权重", minimum=0)
        raw_weights[code] = min(weight, max_single_weight)

    available_portfolio_weight = max(
        0.0, max_position - current_portfolio_exposure
    )
    total = sum(raw_weights.values())
    if available_portfolio_weight <= 0 or total <= 0:
        return {}
    if total > available_portfolio_weight:
        raw_weights = {
            code: weight * available_portfolio_weight / total
            for code, weight in raw_weights.items()
        }

    result = {}
    remaining_cash = cash
    # Existing industry exposure is market value / current equity.
    for code, weight in sorted(raw_weights.items()):
        price = prices.get(code)
        if price is None:
            continue
        price = _finite_number(price, f"{code} 价格", minimum=0,
                               strict_minimum=True)
        industry = industry_by_code.get(code, "未分类")
        sector_used = float(current_industry_exposure.get(industry, 0.0))
        sector_room = max(0.0, max_industry_weight - sector_used)
        budget = min(equity * weight, remaining_cash, equity * sector_room)
        # A tiny tolerance prevents binary floating-point noise from
        # turning an exact lot boundary into one lot less.
        raw_quantity = budget / price
        raw_lots = raw_quantity / lot_size
        if not math.isfinite(raw_quantity) or not math.isfinite(raw_lots):
            raise ValueError(f"{code} 可买数量超出有限计算范围")
        tolerance = 1e-12 * max(1.0, abs(raw_lots))
        rounded_lots = raw_lots + tolerance
        if not math.isfinite(rounded_lots):
            raise ValueError(f"{code} 可买数量超出有限计算范围")
        quantity = int(math.floor(rounded_lots)) * lot_size
        if quantity > 0:
            try:
                amount = quantity * price
            except (OverflowError, TypeError, ValueError) as exc:
                raise ValueError(f"{code} 目标买入金额超出有限计算范围") from exc
            # Floating-point tolerance may round up at a lot boundary; never
            # let that tolerance breach cash, portfolio, or industry budgets.
            while quantity > 0 and (
                not math.isfinite(amount)
                or (
                    amount > budget
                    and not math.isclose(
                        amount, budget, rel_tol=1e-12, abs_tol=1e-8
                    )
                )
            ):
                quantity -= lot_size
                amount = quantity * price
            if quantity <= 0:
                continue
            result[code] = quantity
            remaining_cash -= amount
            current_industry_exposure[industry] = (
                sector_used + amount / equity if equity > 0 else sector_used
            )
    return result
