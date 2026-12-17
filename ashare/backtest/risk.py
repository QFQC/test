def target_quantities(
    signals, equity, prices, cash, max_position=0.95,
    max_single_weight=0.10, lot_size=100, *,
    sizing_mode="equal_weight", volatility_by_code=None,
    risk_budget_per_position=0.03, industry_by_code=None,
    current_industry_exposure=None, max_industry_weight=1.0,
    current_portfolio_exposure=0.0,
):
    """Create lot-rounded buy quantities under stock, portfolio and industry caps.

    sizing_mode='risk_budget' uses target annualized volatility budget / estimated
    annualized volatility. Missing/insufficient volatility falls back to equal weight.
    """
    buys = [s for s in signals if s.action == "buy"]
    if not buys:
        return {}
    if sizing_mode not in ("equal_weight", "risk_budget"):
        raise ValueError("sizing_mode 仅支持 equal_weight/risk_budget")
    volatility_by_code = volatility_by_code or {}
    industry_by_code = industry_by_code or {}
    current_industry_exposure = dict(current_industry_exposure or {})
    equal = min(max_single_weight, max_position / len(buys))
    raw_weights = {}
    for signal in buys:
        if sizing_mode == "risk_budget":
            volatility = volatility_by_code.get(signal.code)
            weight = (
                float(risk_budget_per_position) / float(volatility)
                if volatility is not None and float(volatility) > 0
                else equal
            )
        else:
            weight = signal.target_weight if signal.target_weight is not None else equal
        raw_weights[signal.code] = min(float(weight), max_single_weight)
    available_portfolio_weight = max(
        0.0, float(max_position) - max(0.0, float(current_portfolio_exposure))
    )
    total = sum(raw_weights.values())
    if available_portfolio_weight <= 0:
        return {}
    if total > available_portfolio_weight:
        raw_weights = {
            k: v * available_portfolio_weight / total
            for k, v in raw_weights.items()
        }

    result = {}
    remaining_cash = float(cash)
    # Existing industry exposure is measured as market value / current equity.
    for code, weight in sorted(raw_weights.items()):
        price = prices.get(code)
        if price is None or price <= 0:
            continue
        industry = industry_by_code.get(code, "未分类")
        sector_used = max(0.0, float(current_industry_exposure.get(industry, 0.0)))
        sector_room = max(0.0, float(max_industry_weight) - sector_used)
        budget = min(float(equity) * weight, remaining_cash, float(equity) * sector_room)
        qty = int(budget / price) // lot_size * lot_size
        if qty > 0:
            result[code] = qty
            amount = qty * price
            remaining_cash -= amount
            current_industry_exposure[industry] = sector_used + amount / equity if equity > 0 else sector_used
    return result
