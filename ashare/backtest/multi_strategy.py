"""Multi-strategy portfolio primitives for a shared A-share account.

This module is deliberately independent of database access and market-data loading.
It provides validated strategy specifications, deterministic signal conflict
resolution, shared-capital budgeting, and virtual strategy-sleeve attribution.
The existing single-strategy run_backtest engine is not replaced by this module.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from copy import deepcopy
from datetime import date, datetime
from math import isfinite
from numbers import Real
from typing import Any, Iterable, Mapping

from .models import BacktestError


@dataclass(frozen=True)
class StrategySpec:
    name: str
    weight: float = 1.0
    params: Mapping[str, Any] = field(default_factory=dict)
    stock_pool: tuple[str, ...] | None = None

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("策略名称不能为空")
        object.__setattr__(self, "name", self.name.strip())
        if isinstance(self.weight, bool) or not isinstance(self.weight, Real):
            raise ValueError(f"策略 {self.name} 的 weight 必须是有限正数")
        weight = float(self.weight)
        if not isfinite(weight) or weight <= 0:
            raise ValueError(f"策略 {self.name} 的 weight 必须是有限正数")
        object.__setattr__(self, "weight", weight)
        if not isinstance(self.params, Mapping):
            raise TypeError(f"策略 {self.name} 的 params 必须是映射")
        if self.stock_pool is not None:
            if isinstance(self.stock_pool, (str, bytes)):
                raise ValueError(f"策略 {self.name} 的 stock_pool 必须是代码序列")
            raw_pool = tuple(self.stock_pool)
            if any(not isinstance(code, str) for code in raw_pool):
                raise ValueError(f"策略 {self.name} 的 stock_pool 只能包含字符串代码")
            pool = tuple(code.strip() for code in raw_pool)
            if not pool or any(not code for code in pool) or len(set(pool)) != len(pool):
                raise ValueError(f"策略 {self.name} 的 stock_pool 必须非空且不能重复/含空值")
            object.__setattr__(self, "stock_pool", pool)


@dataclass(frozen=True)
class MergedSignal:
    code: str
    action: str
    signal_date: date
    execute_date: date
    target_weight: float | None
    reason: str
    contributors: tuple[str, ...]
    strategy_allocations: Mapping[str, float]


@dataclass(frozen=True)
class StrategyBudget:
    strategy_name: str
    weight: float
    budget: float


@dataclass
class _SleevePosition:
    quantity: int = 0
    sellable_quantity: int = 0
    cost_basis: float = 0.0


class MultiStrategyConfig:
    """Validated multi-strategy configuration independent of BacktestConfig."""
    def __init__(self, strategies: Iterable[StrategySpec], *,
                 conflict_policy: str = "sell_wins",
                 allocation_mode: str = "fixed_weight"):
        specs = tuple(strategies)
        if len(specs) < 2:
            raise ValueError("多策略组合至少需要两个策略")
        if any(not isinstance(item, StrategySpec) for item in specs):
            raise TypeError("strategies 中的元素必须是 StrategySpec")
        names = [item.name for item in specs]
        if len(set(names)) != len(names):
            raise ValueError("多策略名称不能重复")
        if conflict_policy not in ("sell_wins", "buy_wins", "weighted_vote"):
            raise ValueError("conflict_policy 仅支持 sell_wins/buy_wins/weighted_vote")
        if allocation_mode not in ("fixed_weight", "equal_weight"):
            raise ValueError("allocation_mode 仅支持 fixed_weight/equal_weight")
        self.strategies = specs
        self.conflict_policy = conflict_policy
        self.allocation_mode = allocation_mode


def _normalized_positive_weights(values: Iterable[float]) -> list[float]:
    """Normalize finite positive weights without overflowing their sum."""
    numbers = [float(value) for value in values]
    if not numbers or any(not isfinite(value) or value <= 0 for value in numbers):
        raise ValueError("权重必须是有限正数")
    scale = max(numbers)
    scaled = [value / scale for value in numbers]
    total = sum(scaled)
    if not isfinite(total) or total <= 0:
        raise ValueError("权重总和必须是有限正数")
    return [value / total for value in scaled]


def allocate_strategy_budgets(total_equity: float, available_cash: float,
                              strategies: Iterable[StrategySpec], *,
                              allocation_mode: str = "fixed_weight") -> list[StrategyBudget]:
    """Allocate a single shared cash budget into virtual strategy sleeves.

    The returned budgets are accounting limits, not cash accounts. Their sum
    never exceeds available_cash or total_equity.
    """
    if (
        isinstance(total_equity, bool) or not isinstance(total_equity, Real)
        or isinstance(available_cash, bool) or not isinstance(available_cash, Real)
    ):
        raise ValueError("total_equity 和 available_cash 必须是有限非负数值")
    equity, cash = float(total_equity), float(available_cash)
    if not isfinite(equity) or equity < 0 or not isfinite(cash) or cash < 0:
        raise ValueError("total_equity 和 available_cash 必须是有限非负数")
    if allocation_mode not in ("fixed_weight", "equal_weight"):
        raise ValueError("allocation_mode 仅支持 fixed_weight/equal_weight")
    specs = tuple(strategies)
    if not specs or any(not isinstance(x, StrategySpec) for x in specs):
        raise ValueError("strategies 必须包含至少一个 StrategySpec")
    weights = ([1.0] * len(specs) if allocation_mode == "equal_weight"
               else [float(x.weight) for x in specs])
    normalized = _normalized_positive_weights(weights)
    investable = min(equity, cash)
    return [
        StrategyBudget(x.name, weight, investable * weight)
        for x, weight in zip(specs, normalized)
    ]


def resolve_signal_conflicts(signals_by_strategy: Mapping[str, Iterable[Any]],
                             strategies: Iterable[StrategySpec], *,
                             conflict_policy: str = "sell_wins") -> list[MergedSignal]:
    """Merge validated same-code signals deterministically before shared-account orders."""
    if conflict_policy not in ("sell_wins", "buy_wins", "weighted_vote"):
        raise ValueError("不支持的信号冲突策略")
    if not isinstance(signals_by_strategy, Mapping):
        raise BacktestError("signals_by_strategy 必须是映射")
    specs = tuple(strategies)
    if any(not isinstance(item, StrategySpec) for item in specs):
        raise BacktestError("strategies 中的元素必须是 StrategySpec")
    names = [item.name for item in specs]
    if len(set(names)) != len(names):
        raise BacktestError("策略名称不能重复")
    by_name = {item.name: item for item in specs}
    for name in signals_by_strategy:
        if not isinstance(name, str) or name not in by_name:
            raise BacktestError(f"信号包含未配置策略：{name!r}")

    grouped: dict[str, list[tuple[str, Any, float]]] = {}
    seen = set()
    for name, signals in signals_by_strategy.items():
        if isinstance(signals, (str, bytes)):
            raise BacktestError(f"策略 {name} 的信号必须是信号对象序列")
        try:
            iterator = iter(signals)
        except TypeError as exc:
            raise BacktestError(f"策略 {name} 的信号必须可迭代") from exc
        spec = by_name[name]
        for signal in iterator:
            code_value = getattr(signal, "code", None)
            action_value = getattr(signal, "action", None)
            signal_date = getattr(signal, "signal_date", None)
            execute_date = getattr(signal, "execute_date", None)
            reason = getattr(signal, "reason", "")
            if (not isinstance(code_value, str) or not code_value.strip()
                    or not isinstance(action_value, str)
                    or action_value.strip().lower() not in ("buy", "sell")
                    or type(signal_date) is not date or type(execute_date) is not date
                    or execute_date <= signal_date
                    or not isinstance(reason, str)):
                raise BacktestError(f"策略 {name} 返回了无效信号")
            code = code_value.strip()
            action = action_value.strip().lower()
            target_weight = getattr(signal, "target_weight", None)
            if target_weight is not None:
                if (isinstance(target_weight, bool) or not isinstance(target_weight, Real)
                        or not isfinite(float(target_weight))
                        or not 0 <= float(target_weight) <= 1):
                    raise BacktestError(f"策略 {name} 的 target_weight 必须是 [0,1] 内的有限数值")
            key = (name, code)
            if key in seen:
                raise BacktestError(f"策略 {name} 对 {code} 返回重复信号")
            seen.add(key)
            grouped.setdefault(code, []).append((name, signal, float(spec.weight)))

    merged = []
    for code in sorted(grouped):
        entries = grouped[code]
        dates = {(item.signal_date, item.execute_date) for _, item, _ in entries}
        if len(dates) != 1:
            raise BacktestError(f"股票 {code} 的策略信号日期不一致")
        actions = {item.action.strip().lower() for _, item, _ in entries}
        if len(actions) == 1:
            action = next(iter(actions))
            selected = entries
        elif conflict_policy == "sell_wins":
            action = "sell"
            selected = [entry for entry in entries if entry[1].action.strip().lower() == action]
        elif conflict_policy == "buy_wins":
            action = "buy"
            selected = [entry for entry in entries if entry[1].action.strip().lower() == action]
        else:
            scale = max(weight for _, _, weight in entries)
            votes = {
                side: sum(
                    weight / scale for _, sig, weight in entries
                    if sig.action.strip().lower() == side
                )
                for side in ("buy", "sell")
            }
            if votes["buy"] == votes["sell"]:
                continue
            action = "buy" if votes["buy"] > votes["sell"] else "sell"
            selected = [entry for entry in entries
                        if entry[1].action.strip().lower() == action]
        selected_weights = _normalized_positive_weights(
            weight for _, _, weight in selected
        )
        allocations = {
            name: normalized_weight
            for (name, _, _), normalized_weight in zip(selected, selected_weights)
        }
        targets = [
            (float(sig.target_weight), normalized_weight)
            for (_, sig, _), normalized_weight in zip(selected, selected_weights)
            if getattr(sig, "target_weight", None) is not None
        ]
        target_weight_sum = sum(weight for _, weight in targets)
        target = (
            sum(value * weight for value, weight in targets) / target_weight_sum
            if targets and action == "buy" else None
        )
        reason = "; ".join(
            f"{name}:{getattr(sig, 'reason', '')}".rstrip(": ")
            for name, sig, _ in selected
        )
        signal_date, execute_date = next(iter(dates))
        merged.append(MergedSignal(
            code, action, signal_date, execute_date, target, reason,
            tuple(name for name, _, _ in selected), allocations,
        ))
    return merged


def _require_ledger_code(code: Any) -> str:
    if not isinstance(code, str) or not code.strip():
        raise ValueError("证券代码必须是非空字符串")
    return code.strip()


def _require_ledger_date(value: Any, field_name: str = "trade_date") -> date:
    if type(value) is not date:
        raise ValueError(f"{field_name} 必须是纯日期")
    return value


def _require_ledger_real(value: Any, field_name: str, *, minimum: float | None = None,
                         allow_negative: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{field_name} 必须是有限数值")
    normalized = float(value)
    if not isfinite(normalized) or (minimum is not None and normalized < minimum):
        raise ValueError(f"{field_name} 必须是有限有效数值")
    if not allow_negative and minimum is None and normalized < 0:
        raise ValueError(f"{field_name} 必须是有限非负数")
    return normalized


def _normalize_entitlement_quantities(values: Mapping[str, int]) -> dict[str, int]:
    if not isinstance(values, Mapping):
        raise ValueError("entitlement_quantities 必须是映射")
    result = {}
    seen_names = set()
    for name, quantity in values.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("权益归属策略名称必须是非空字符串")
        if (
            isinstance(quantity, bool) or not isinstance(quantity, int)
            or quantity < 0 or quantity > 2**63 - 1
        ):
            raise ValueError("权益数量必须是非负 int64 整数")
        normalized_name = name.strip()
        if normalized_name in seen_names:
            raise ValueError(f"权益归属策略名称规范化后重复：{normalized_name}")
        seen_names.add(normalized_name)
        if quantity:
            result[normalized_name] = quantity
    if sum(result.values()) > 2**63 - 1:
        raise ValueError("权益总数量超过 int64 上限")
    return result


class StrategySleeveLedger:
    """Virtual ownership ledger over one physical portfolio position.

    Call register_buy_fill/register_sell_fill for each actual partial fill.
    Strategy-originated sells can be restricted to the contributing sleeves;
    portfolio risk exits and delisting settlements may sell across all sleeves.
    One physical broker position is retained while fills remain attributable.
    """
    def __init__(self, initial_cash: float = 0.0,
                 strategy_weights: Mapping[str, float] | None = None):
        self._positions: dict[str, dict[str, _SleevePosition]] = {}
        self.realized: list[dict] = []
        self.cash_by_strategy: dict[str, float] = {}
        self.dividend_receivables_by_event: dict[str, dict[str, float]] = {}
        self.dividend_receivable_pay_dates: dict[str, date] = {}
        self.settled_dividend_events: dict[str, date] = {}
        initial = _require_ledger_real(initial_cash, "initial_cash")
        if strategy_weights is not None:
            if not isinstance(strategy_weights, Mapping):
                raise ValueError("strategy_weights 必须是映射")
            weights = self._normalize_allocations(strategy_weights)
            allocated = 0.0
            names = sorted(weights)
            for index, name in enumerate(names):
                amount = initial - allocated if index == len(names) - 1 else initial * weights[name]
                allocated += amount
                self.cash_by_strategy[name] = amount

    def _require_known_strategies(self, names: Iterable[str], operation: str) -> None:
        unknown = sorted(set(names) - set(self.cash_by_strategy))
        if unknown:
            raise BacktestError(
                f"{operation}引用未配置的策略虚拟账户：{unknown}"
            )

    @staticmethod
    def _normalize_allocations(allocations: Mapping[str, float]) -> dict[str, float]:
        if not allocations:
            raise ValueError("strategy_allocations 不能为空")
        cleaned = {}
        seen_names = set()
        for name, weight in allocations.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("策略分配权重必须是有限非负数，且策略名不能为空")
            value = _require_ledger_real(weight, "策略分配权重")
            normalized_name = name.strip()
            if normalized_name in seen_names:
                raise ValueError(f"策略名称规范化后重复：{normalized_name}")
            seen_names.add(normalized_name)
            if value > 0:
                cleaned[normalized_name] = value
        if not cleaned:
            raise ValueError("策略分配权重之和必须大于零")
        normalized = _normalized_positive_weights(cleaned.values())
        return {
            name: weight
            for name, weight in zip(cleaned, normalized)
        }

    def register_buy_fill(self, code: str, quantity: int, total_cost: float,
                          allocations: Mapping[str, float], trade_date: date) -> dict[str, int]:
        """Apply a buy fill atomically across sleeve positions and cash."""
        staged = deepcopy(self)
        assigned = staged._register_buy_fill_inplace(
            code, quantity, total_cost, allocations, trade_date
        )
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)
        return assigned

    def _register_buy_fill_inplace(self, code: str, quantity: int, total_cost: float,
                                   allocations: Mapping[str, float],
                                   trade_date: date) -> dict[str, int]:
        if (
            isinstance(quantity, bool) or not isinstance(quantity, int)
            or quantity <= 0 or quantity > 2**63 - 1
        ):
            raise ValueError("成交数量必须是正整数且不超过 int64 上限")
        key = _require_ledger_code(code)
        _require_ledger_date(trade_date)
        cost = _require_ledger_real(total_cost, "total_cost")
        weights = self._normalize_allocations(allocations)
        self._require_known_strategies(weights, "买入成交")
        qty = int(quantity)
        raw = {k: qty * w for k, w in weights.items()}
        assigned = {k: int(v) for k, v in raw.items()}
        remainder = qty - sum(assigned.values())
        order = sorted(weights, key=lambda k: (raw[k] - assigned[k], weights[k], k), reverse=True)
        for name in order[:remainder]:
            assigned[name] += 1
        names = [n for n, q in assigned.items() if q]
        book = self._positions.get(key, {})
        # Validate integer position bounds before cash checks so an overflowing
        # share count cannot be masked by an unrelated insufficient-cash error.
        for name in names:
            current = book.get(name, _SleevePosition()).quantity
            if current + assigned[name] > 2**63 - 1:
                raise BacktestError(
                    f"策略 {name} 买入后持仓数量超过 int64 上限"
                )

        cost_by_strategy = {}
        allocated_cost = 0.0
        for index, name in enumerate(names):
            part_qty = assigned[name]
            part_cost = (
                cost - allocated_cost if index == len(names) - 1
                else cost * part_qty / qty
            )
            allocated_cost += part_cost
            available = _require_ledger_real(
                self.cash_by_strategy.get(name, 0.0),
                f"策略 {name} 可用现金",
            )
            if part_cost > available + 1e-8:
                raise BacktestError(
                    f"策略 {name} 买入成交资金不足：需要 {part_cost:.2f}，"
                    f"可用现金 {available:.2f}"
                )
            cost_by_strategy[name] = part_cost
        book = self._positions.setdefault(key, {})
        for name in names:
            pos = book.setdefault(name, _SleevePosition())
            pos.quantity += assigned[name]
            pos.cost_basis += cost_by_strategy[name]
            self.cash_by_strategy[name] -= cost_by_strategy[name]
        return assigned

    def sellable_quantity_by_strategy(self, code: str) -> dict[str, int]:
        """Return the currently sellable sleeve quantity for one security."""
        book = self._positions.get(_require_ledger_code(code), {})
        return {
            name: int(position.sellable_quantity)
            for name, position in sorted(book.items())
            if position.sellable_quantity > 0
        }

    def positions_for_strategy(self, strategy_name: str) -> list[dict]:
        """Return only the positions owned by one configured strategy sleeve."""
        if not isinstance(strategy_name, str) or not strategy_name.strip():
            raise ValueError("strategy_name 必须是非空字符串")
        name = strategy_name.strip()
        self._require_known_strategies([name], "读取策略持仓")
        rows = []
        for code, by_strategy in sorted(self._positions.items()):
            position = by_strategy.get(name)
            if position is None or position.quantity <= 0:
                continue
            rows.append({
                "code": code,
                "quantity": int(position.quantity),
                "sellable_quantity": int(position.sellable_quantity),
            })
        return rows

    def sellable_quantity(self, code: str,
                          strategy_names: Iterable[str] | None = None) -> int:
        """Return sellable quantity, optionally restricted to selected strategies."""
        quantities = self.sellable_quantity_by_strategy(code)
        if strategy_names is None:
            return sum(quantities.values())
        if isinstance(strategy_names, (str, bytes)):
            raise ValueError("strategy_names 必须是策略名称序列")
        selected = set()
        for name in strategy_names:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("策略名称必须是非空字符串")
            selected.add(name.strip())
        return sum(quantity for name, quantity in quantities.items() if name in selected)

    def register_sell_fill(self, code: str, quantity: int, net_proceeds: float,
                           trade_date: date, *,
                           strategy_names: Iterable[str] | None = None,
                           total_cost_basis: float | None = None) -> list[dict]:
        """Apply a sell fill atomically across sleeve ownership and cash."""
        staged = deepcopy(self)
        records = staged._register_sell_fill_inplace(
            code, quantity, net_proceeds, trade_date,
            strategy_names=strategy_names,
            total_cost_basis=total_cost_basis,
        )
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)
        return records

    def _register_sell_fill_inplace(self, code: str, quantity: int, net_proceeds: float,
                           trade_date: date, *,
                           strategy_names: Iterable[str] | None = None,
                           total_cost_basis: float | None = None) -> list[dict]:
        """Apply an actual sell fill to selected sleeves and their cash ledgers.

        ``total_cost_basis`` is the physical Portfolio's aggregate pre-fill cost
        basis. When supplied, sleeve cost basis is first normalized to the same
        pooled-average-cost convention used by Portfolio.apply_sell. This keeps
        aggregate cost basis and realized P&L exactly reconcilable even when a
        strategy liquidates only its own sleeve while other strategies keep holding.
        """
        if (
            isinstance(quantity, bool) or not isinstance(quantity, int)
            or quantity <= 0 or quantity > 2**63 - 1
        ):
            raise ValueError("卖出数量必须是正整数且不超过 int64 上限")
        qty = int(quantity)
        proceeds = _require_ledger_real(net_proceeds, "net_proceeds")
        _require_ledger_date(trade_date)
        key = _require_ledger_code(code)
        book = self._positions.get(key, {})
        if isinstance(strategy_names, (str, bytes)):
            raise ValueError("strategy_names 必须是策略名称序列")
        selected_names = None
        if strategy_names is not None:
            selected_names = set()
            for name in strategy_names:
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("策略名称必须是非空字符串")
                selected_names.add(name.strip())
            self._require_known_strategies(selected_names, "卖出成交")
        eligible = {
            name: position for name, position in book.items()
            if position.sellable_quantity > 0
            and (selected_names is None or name in selected_names)
        }
        total_qty = sum(position.sellable_quantity for position in eligible.values())
        if qty > total_qty:
            raise BacktestError(
                f"策略虚拟可卖持仓不足：{code} 要卖 {qty}，指定策略仅有 {total_qty}"
            )
        if total_qty <= 0:
            raise BacktestError(f"策略虚拟持仓没有可卖数量：{code}")

        pooled_unit_cost = None
        if total_cost_basis is not None:
            physical_cost = _require_ledger_real(total_cost_basis, "total_cost_basis")
            sleeve_quantity = sum(position.quantity for position in book.values())
            sleeve_cost = sum(position.cost_basis for position in book.values())
            if sleeve_quantity <= 0:
                raise BacktestError(f"{code} 策略虚拟持仓数量为零，无法分配卖出成本")
            if abs(sleeve_cost - physical_cost) > 0.05:
                raise BacktestError(
                    f"{code} 卖出前策略虚拟成本与组合成本不平："
                    f"{sleeve_cost:.4f} != {physical_cost:.4f}"
                )
            # Portfolio uses one weighted-average cost for the physical position.
            # Normalize all sleeves before allocating the selected sell quantity.
            allocated = 0.0
            names_all = sorted(book)
            for index, name in enumerate(names_all):
                position = book[name]
                part = (
                    physical_cost - allocated if index == len(names_all) - 1
                    else physical_cost * position.quantity / sleeve_quantity
                )
                position.cost_basis = part
                allocated += part
            pooled_unit_cost = physical_cost / sleeve_quantity

        raw = {
            name: qty * position.sellable_quantity / total_qty
            for name, position in eligible.items()
        }
        portions = {name: int(value) for name, value in raw.items()}
        remainder = qty - sum(portions.values())
        order = sorted(
            raw,
            key=lambda name: (
                raw[name] - portions[name], eligible[name].sellable_quantity, name
            ),
            reverse=True,
        )
        for name in order[:remainder]:
            portions[name] += 1

        allocated_proceeds = 0.0
        allocated_cost = 0.0
        records = []
        active = [name for name in sorted(portions) if portions[name] > 0]
        for index, name in enumerate(active):
            position = book[name]
            sold = portions[name]
            if pooled_unit_cost is None:
                cost = position.cost_basis * sold / position.quantity
            else:
                cost = (
                    pooled_unit_cost * sold if index < len(active) - 1
                    else float(total_cost_basis) * qty / sleeve_quantity - allocated_cost
                )
            allocated_cost += cost
            cash = (
                proceeds - allocated_proceeds if index == len(active) - 1
                else proceeds * sold / qty
            )
            allocated_proceeds += cash
            pnl = cash - cost
            position.quantity -= sold
            position.sellable_quantity -= sold
            position.cost_basis -= cost
            if position.cost_basis < 0 and position.cost_basis > -1e-7:
                position.cost_basis = 0.0
            if position.quantity < 0 or position.sellable_quantity < 0 or position.cost_basis < -1e-6:
                raise BacktestError(f"{code}/{name} 卖出后策略虚拟持仓账本出现负数")
            new_cash = self.cash_by_strategy.get(name, 0.0) + cash
            if not isfinite(new_cash) or new_cash < -1e-8:
                raise BacktestError(f"{name} 卖出成交后策略现金溢出或无效")
            self.cash_by_strategy[name] = max(0.0, new_cash)
            if position.quantity == 0:
                position.cost_basis = 0.0
            record = {
                "code": key, "strategy_name": name,
                "trade_date": trade_date.isoformat(), "quantity": sold,
                "cost_basis": cost, "net_proceeds": cash,
                "realized_pnl": pnl,
            }
            self.realized.append(record)
            records.append(record)

        self._positions[key] = {
            name: position for name, position in book.items()
            if position.quantity > 0
        }
        if not self._positions[key]:
            self._positions.pop(key, None)
        return records

    def register_forced_cash_settlement(self, code: str, quantity: int,
                                        net_proceeds: float, trade_date: date, *,
                                        total_cost_basis: float) -> list[dict]:
        """Settle every share regardless of T+1 sellability atomically."""
        staged = deepcopy(self)
        records = staged._register_forced_cash_settlement_inplace(
            code, quantity, net_proceeds, trade_date,
            total_cost_basis=total_cost_basis,
        )
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)
        return records

    def _register_forced_cash_settlement_inplace(
        self, code: str, quantity: int, net_proceeds: float,
        trade_date: date, *, total_cost_basis: float,
    ) -> list[dict]:
        """Settle all shares regardless of T+1 sellability on a staged ledger."""
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("强制结算数量必须是正整数")
        key = _require_ledger_code(code)
        _require_ledger_date(trade_date)
        _require_ledger_real(net_proceeds, "net_proceeds")
        _require_ledger_real(total_cost_basis, "total_cost_basis")
        book = self._positions.get(key, {})
        physical_quantity = sum(pos.quantity for pos in book.values())
        if physical_quantity != quantity:
            raise BacktestError(
                f"{code} 强制结算数量与策略账本不一致：{physical_quantity} != {quantity}"
            )
        # Reuse the common pooled-cost allocation path on this private stage.
        for pos in book.values():
            pos.sellable_quantity = pos.quantity
        return self._register_sell_fill_inplace(
            code, quantity, net_proceeds, trade_date,
            total_cost_basis=total_cost_basis,
        )

    def apply_share_ratio(self, code: str, ratio: float) -> None:
        """Apply a share-only corporate action to sleeve quantities and unit costs.

        Fractional quantities are rejected; cash-in-lieu must be reconciled by the
        corporate-action layer before calling this method.
        """
        key = _require_ledger_code(code)
        value = _require_ledger_real(ratio, "ratio", minimum=1e-300)
        book = self._positions.get(key, {})
        # Validate every sleeve first. A later fractional entitlement must not
        # leave earlier sleeves converted and the ledger only partially updated.
        converted = {}
        for name, pos in book.items():
            new_qty = pos.quantity * value
            new_sellable = pos.sellable_quantity * value
            if not isfinite(new_qty) or not isfinite(new_sellable):
                raise BacktestError(
                    f"{code}/{name} 换算后的持仓数量超出有限数值范围"
                )
            rounded = round(new_qty)
            rounded_sellable = round(new_sellable)
            if rounded <= 0:
                raise BacktestError(
                    f"{code}/{name} 换算后持仓数量归零；需先处理零碎股现金补偿"
                )
            if abs(new_qty - rounded) > 1e-8:
                raise BacktestError(f"{code}/{name} 换算后产生零碎股，需先处理现金补偿")
            if abs(new_sellable - rounded_sellable) > 1e-8:
                raise BacktestError(
                    f"{code}/{name} 可卖数量换算产生零碎股，需先处理 T+1 权益归属"
                )
            if (
                rounded_sellable < 0 or rounded_sellable > rounded
                or rounded > 2**63 - 1 or rounded_sellable > 2**63 - 1
            ):
                raise BacktestError(f"{code}/{name} 换算后的持仓/可卖数量超过 int64 范围")
            converted[name] = (int(rounded), int(rounded_sellable))
        for name, (quantity, sellable_quantity) in converted.items():
            pos = book[name]
            pos.quantity = quantity
            pos.sellable_quantity = sellable_quantity



    def register_rights_payment(
        self, amount: float, entitlement_quantities: Mapping[str, int],
        share_quantity: int | None = None,
    ) -> None:
        """Debit rights cash in the same sleeve proportions as credited whole shares."""
        staged = deepcopy(self)
        staged._register_rights_payment_inplace(
            amount, entitlement_quantities, share_quantity
        )
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)

    def _register_rights_payment_inplace(
        self, amount: float, entitlement_quantities: Mapping[str, int],
        share_quantity: int | None = None,
    ) -> None:
        """Debit subscription cash from sleeves receiving whole rights shares."""
        cash = _require_ledger_real(amount, "配股缴款金额")
        quantities = _normalize_entitlement_quantities(entitlement_quantities)
        self._require_known_strategies(quantities, "配股缴款")
        total = sum(quantities.values())
        if cash <= 1e-12:
            return
        if total <= 0:
            raise BacktestError("配股缴款没有对应的策略记录日权益")
        if share_quantity is None:
            weights = quantities
        else:
            if (isinstance(share_quantity, bool) or not isinstance(share_quantity, int)
                    or share_quantity < 0 or share_quantity > 2**63 - 1):
                raise ValueError("配股缴款股份数量必须是非负 int64 整数")
            raw = {name: share_quantity * value / total for name, value in quantities.items()}
            assigned = {name: int(value) for name, value in raw.items()}
            remainder = share_quantity - sum(assigned.values())
            order = sorted(
                raw, key=lambda name: (
                    raw[name] - assigned[name], quantities[name], name
                ), reverse=True,
            )
            for name in order[:remainder]:
                assigned[name] += 1
            weights = assigned
        weight_total = sum(weights.values())
        if weight_total <= 0:
            raise BacktestError("配股缴款没有获得整数股份的策略归属")
        allocated = 0.0
        names = [name for name in sorted(weights) if weights[name] > 0]
        debits = {}
        for index, name in enumerate(names):
            part = cash - allocated if index == len(names) - 1 else cash * (weights[name] / weight_total)
            allocated += part
            available = _require_ledger_real(
                self.cash_by_strategy.get(name, 0.0),
                f"策略 {name} 可用现金",
            )
            if part > available + 1e-8:
                raise BacktestError(
                    f"策略 {name} 配股缴款资金不足：需要 {part:.2f}，"
                    f"可用现金 {available:.2f}"
                )
            debits[name] = part
        for name, part in debits.items():
            self.cash_by_strategy[name] = self.cash_by_strategy.get(name, 0.0) - part

    def apply_rights_credit(self, code: str, quantity: int, total_cost: float,
                            entitlement_quantities: Mapping[str, int]) -> None:
        """Credit rights shares atomically to record-date strategy sleeves."""
        staged = deepcopy(self)
        staged._apply_rights_credit_inplace(
            code, quantity, total_cost, entitlement_quantities
        )
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)

    def _apply_rights_credit_inplace(
        self, code: str, quantity: int, total_cost: float,
        entitlement_quantities: Mapping[str, int],
    ) -> None:
        """Allocate newly credited rights shares and subscription cost to record-date sleeves."""
        if (
            isinstance(quantity, bool) or not isinstance(quantity, int)
            or quantity < 0 or quantity > 2**63 - 1
        ):
            raise ValueError("配股到账数量必须是非负 int64 整数")
        key = _require_ledger_code(code)
        cost = _require_ledger_real(total_cost, "配股成本")
        quantities = _normalize_entitlement_quantities(entitlement_quantities)
        self._require_known_strategies(quantities, "配股到账")
        total_entitled = sum(quantities.values())
        if quantity == 0:
            return
        if total_entitled <= 0:
            raise BacktestError(f"{code} 配股到账但没有记录日策略权益归属")
        raw = {name: quantity * value / total_entitled for name, value in quantities.items()}
        assigned = {name: int(value) for name, value in raw.items()}
        remainder = quantity - sum(assigned.values())
        order = sorted(raw, key=lambda n: (raw[n] - assigned[n], quantities[n], n), reverse=True)
        for name in order[:remainder]:
            assigned[name] += 1
        recipients = [name for name in sorted(quantities) if assigned.get(name, 0) > 0]
        recipient_weight = sum(assigned[name] for name in recipients)
        if not recipients or recipient_weight <= 0:
            raise BacktestError(f"{code} 配股数量无法分配到策略虚拟持仓")
        book = self._positions.setdefault(key, {})
        allocated_cost = 0.0
        for index, name in enumerate(recipients):
            part_cost = (
                cost - allocated_cost if index == len(recipients) - 1
                else cost * (assigned[name] / recipient_weight)
            )
            allocated_cost += part_cost
            pos = book.setdefault(name, _SleevePosition())
            new_quantity = pos.quantity + assigned[name]
            new_sellable = pos.sellable_quantity + assigned[name]
            new_cost_basis = pos.cost_basis + part_cost
            if new_quantity > 2**63 - 1 or new_sellable > 2**63 - 1:
                raise BacktestError(
                    f"{code}/{name} 配股到账后持仓数量超过 int64 上限"
                )
            if not isfinite(new_cost_basis):
                raise BacktestError(f"{code}/{name} 配股到账后成本溢出")
            pos.quantity = new_quantity
            pos.sellable_quantity = new_sellable
            pos.cost_basis = new_cost_basis

    def register_cash_receivable(
        self, event_id: str, amount: float,
        entitlement_quantities: Mapping[str, int], pay_date: date,
    ) -> dict[str, float]:
        """Allocate an unpaid cash distribution to record-date strategy sleeves."""
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("策略股利应收事件编号必须是非空字符串")
        key = event_id.strip()
        value = _require_ledger_real(amount, "策略股利应收金额")
        if (
            not key or key in self.dividend_receivables_by_event
            or key in self.settled_dividend_events
        ):
            raise BacktestError("策略股利应收事件编号不能为空且不得重复（包括已结算事件）")
        _require_ledger_date(pay_date, "pay_date")
        quantities = _normalize_entitlement_quantities(entitlement_quantities)
        self._require_known_strategies(quantities, "股利应收")
        total = sum(quantities.values())
        if value > 1e-12 and total <= 0:
            raise BacktestError("现金分红应收无法分配：记录日没有策略持仓归属")
        allocations = {}
        allocated = 0.0
        names = sorted(quantities)
        for index, name in enumerate(names):
            part = value - allocated if index == len(names) - 1 else value * (quantities[name] / total)
            allocated += part
            allocations[name] = part
        if allocations:
            self.dividend_receivables_by_event[key] = allocations
            self.dividend_receivable_pay_dates[key] = pay_date
        return allocations

    def settle_cash_receivable(self, event_id: str, trade_date: date) -> float:
        """Settle a dividend receivable atomically into strategy cash."""
        staged = deepcopy(self)
        total = staged._settle_cash_receivable_inplace(event_id, trade_date)
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)
        return total

    def _settle_cash_receivable_inplace(
        self, event_id: str, trade_date: date
    ) -> float:
        """Move an accrued sleeve dividend right into sleeve cash on payment date."""
        _require_ledger_date(trade_date)
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("策略股利应收事件编号必须是非空字符串")
        key = event_id.strip()
        allocations = self.dividend_receivables_by_event.get(key)
        if allocations is None:
            raise BacktestError(f"找不到策略股利应收记录：{key}")
        pay_date = self.dividend_receivable_pay_dates.get(key)
        if not isinstance(pay_date, date) or isinstance(pay_date, datetime):
            raise BacktestError(f"策略股利应收记录缺少有效派息日期：{key}")
        if trade_date < pay_date:
            raise BacktestError(f"策略股利尚未到派息日：{key}")
        new_balances = {}
        total = 0.0
        for name, amount in sorted(allocations.items()):
            value = float(amount)
            new_cash = self.cash_by_strategy.get(name, 0.0) + value
            if not isfinite(new_cash) or new_cash < -1e-8:
                raise BacktestError(f"{name} 股利到账后策略现金溢出或无效")
            new_total = total + value
            if not isfinite(new_total):
                raise BacktestError("策略股利到账总额溢出")
            new_balances[name] = max(0.0, new_cash)
            total = new_total
        self.dividend_receivables_by_event.pop(key)
        self.dividend_receivable_pay_dates.pop(key)
        self.settled_dividend_events[key] = trade_date
        for name, amount in sorted(allocations.items()):
            value = float(amount)
            self.cash_by_strategy[name] = new_balances[name]
            self.realized.append({
                "code": "", "strategy_name": name,
                "trade_date": trade_date.isoformat(), "quantity": 0,
                "cost_basis": 0.0, "net_proceeds": value,
                "realized_pnl": value, "event_type": "cash_dividend",
            })
        return total

    def total_dividend_receivables(self) -> float:
        return sum(
            float(amount)
            for allocations in self.dividend_receivables_by_event.values()
            for amount in allocations.values()
        )

    def register_cash_income(self, code: str, amount: float,
                             entitlement_quantities: Mapping[str, int],
                             trade_date: date) -> list[dict]:
        """Attribute cash income atomically across entitled strategy sleeves."""
        staged = deepcopy(self)
        records = staged._register_cash_income_inplace(
            code, amount, entitlement_quantities, trade_date
        )
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)
        return records

    def _register_cash_income_inplace(
        self, code: str, amount: float,
        entitlement_quantities: Mapping[str, int], trade_date: date,
    ) -> list[dict]:
        """Attribute a cash distribution using record-date sleeve quantities."""
        key = _require_ledger_code(code)
        cash = _require_ledger_real(amount, "现金分配金额", allow_negative=True)
        _require_ledger_date(trade_date)
        quantities = _normalize_entitlement_quantities(entitlement_quantities)
        self._require_known_strategies(quantities, "现金收入")
        total = sum(quantities.values())
        if total <= 0 or abs(cash) <= 1e-12:
            return []
        records = []
        allocated = 0.0
        names = sorted(quantities)
        for index, name in enumerate(names):
            part = cash - allocated if index == len(names) - 1 else cash * (quantities[name] / total)
            allocated += part
            if part < -1e-12:
                available = _require_ledger_real(
                    self.cash_by_strategy.get(name, 0.0),
                    f"策略 {name} 可用现金",
                )
                if -part > available + 1e-8:
                    raise BacktestError(
                        f"策略 {name} 现金收入冲正资金不足：需要 {-part:.2f}，"
                        f"可用现金 {available:.2f}"
                    )
            new_cash = self.cash_by_strategy.get(name, 0.0) + part
            if not isfinite(new_cash) or new_cash < -1e-8:
                raise BacktestError(f"{name} 现金收入入账后策略现金溢出或无效")
            record = {
                "code": key, "strategy_name": name,
                "trade_date": trade_date.isoformat(), "quantity": quantities[name],
                "cost_basis": 0.0, "net_proceeds": part,
                "realized_pnl": part, "event_type": "cash_dividend",
            }
            self.realized.append(record)
            self.cash_by_strategy[name] = max(0.0, new_cash)
            records.append(record)
        return records

    def reconcile_position(self, code: str, total_quantity: int, total_cost_basis: float,
                           trade_date: date, event_type: str = "corporate_action",
                           sellable_quantity: int | None = None) -> None:
        """Reconcile physical and sleeve positions atomically."""
        staged = deepcopy(self)
        staged._reconcile_position_inplace(
            code, total_quantity, total_cost_basis, trade_date,
            event_type, sellable_quantity,
        )
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)

    def _reconcile_position_inplace(
        self, code: str, total_quantity: int, total_cost_basis: float,
        trade_date: date, event_type: str = "corporate_action",
        sellable_quantity: int | None = None,
    ) -> None:
        """Reconcile sleeve ownership to the physical portfolio after a corporate action.

        Quantities are apportioned by prior sleeve ownership using largest remainders;
        aggregate cost basis is preserved at the physical portfolio's new total.
        """
        key = _require_ledger_code(code)
        _require_ledger_date(trade_date)
        if (isinstance(total_quantity, bool) or not isinstance(total_quantity, int)
                or total_quantity < 0 or total_quantity > 2**63 - 1):
            raise ValueError("total_quantity 必须是 int64 范围内的非负整数")
        qty = total_quantity
        cost = _require_ledger_real(total_cost_basis, "total_cost_basis")
        if sellable_quantity is not None and (
            isinstance(sellable_quantity, bool)
            or not isinstance(sellable_quantity, int)
            or sellable_quantity < 0
            or sellable_quantity > 2**63 - 1
        ):
            raise ValueError("sellable_quantity 必须是 int64 范围内的非负整数")
        sellable = qty if sellable_quantity is None else sellable_quantity
        if qty < 0 or sellable < 0 or sellable > qty or not isfinite(cost) or cost < -1e-8:
            raise ValueError("组合持仓数量/可卖数量/成本无效")
        book = self._positions.get(key, {})
        old_total = sum(p.quantity for p in book.values())
        if old_total > 2**63 - 1:
            raise BacktestError(f"{key} 公司行为前策略合计持仓数量超过 int64 上限")
        old_cost = sum(p.cost_basis for p in book.values())
        if not isfinite(old_cost) or old_cost < -1e-8:
            raise BacktestError(f"{key} 公司行为前策略合计成本无效")
        if qty == 0:
            if sellable != 0 or cost > 1e-8:
                raise ValueError("零持仓时可卖数量和成本必须为零")
            self._positions.pop(key, None)
            return
        if old_total <= 0:
            raise BacktestError(
                f"{key} 公司行为后存在 {qty} 股实盘持仓，但没有对应策略虚拟持仓"
            )
        raw = {name: qty * pos.quantity / old_total for name, pos in book.items()}
        assigned = {name: int(value) for name, value in raw.items()}
        remainder = qty - sum(assigned.values())
        order = sorted(raw, key=lambda n: (raw[n] - assigned[n], book[n].quantity, n), reverse=True)
        for name in order[:remainder]:
            assigned[name] += 1
        # Allocate sellable shares with largest remainders as well. Flooring
        # each sleeve independently can silently strand physical sellable shares
        # after a corporate action (e.g. 2 sellable shares across 2 sleeves).
        raw_sellable = {
            name: sellable * assigned.get(name, 0) / qty
            for name in book
        }
        assigned_sellable = {
            name: min(assigned.get(name, 0), int(value))
            for name, value in raw_sellable.items()
        }
        sellable_remainder = sellable - sum(assigned_sellable.values())
        sellable_order = sorted(
            book,
            key=lambda name: (
                raw_sellable[name] - int(raw_sellable[name]),
                assigned.get(name, 0),
                name,
            ),
            reverse=True,
        )
        for name in sellable_order:
            if sellable_remainder <= 0:
                break
            if assigned_sellable[name] < assigned.get(name, 0):
                assigned_sellable[name] += 1
                sellable_remainder -= 1
        if sellable_remainder:
            raise BacktestError(
                f"{key} 公司行为后策略可卖数量无法完整分配"
            )

        allocated_cost = 0.0
        active_names = [name for name in sorted(book) if assigned.get(name, 0) > 0]
        for index, name in enumerate(sorted(book)):
            pos = book[name]
            pos.quantity = assigned.get(name, 0)
            pos.sellable_quantity = assigned_sellable[name]
            if pos.quantity > 0:
                if old_cost > 0:
                    part_cost = (
                        cost - allocated_cost if name == active_names[-1]
                        else cost * (pos.cost_basis / old_cost)
                    )
                else:
                    part_cost = cost * pos.quantity / qty
                if not isfinite(part_cost) or part_cost < -1e-8:
                    raise BacktestError(f"{key}/{name} 公司行为后策略成本无效")
                pos.cost_basis = max(0.0, part_cost)
                allocated_cost += pos.cost_basis
            else:
                book.pop(name, None)
        if book:
            residue = cost - sum(p.cost_basis for p in book.values())
            if not isfinite(residue) or abs(residue) > max(0.02, abs(cost) * 1e-10):
                # Keep the physical aggregate exactly reconcilable without
                # assigning a materially negative or unbounded cost remainder.
                raise BacktestError(f"{key} 公司行为后策略成本分配无法对账")
            last = sorted(book)[-1]
            adjusted = book[last].cost_basis + residue
            if not isfinite(adjusted) or adjusted < -1e-8:
                raise BacktestError(f"{key}/{last} 公司行为后成本余额无效")
            book[last].cost_basis = max(0.0, adjusted)
        if book:
            sellable_assigned = sum(pos.sellable_quantity for pos in book.values())
            sellable_remainder = sellable - sellable_assigned
            for name in sorted(book, key=lambda n: (book[n].quantity - book[n].sellable_quantity, n), reverse=True):
                if sellable_remainder <= 0:
                    break
                capacity = book[name].quantity - book[name].sellable_quantity
                grant = min(capacity, sellable_remainder)
                book[name].sellable_quantity += grant
                sellable_remainder -= grant
            # Assign floating-point residue deterministically to the final sleeve.
            last = sorted(book)[-1]
            residue = cost - sum(p.cost_basis for p in book.values())
            book[last].cost_basis += residue
            self._positions[key] = book
        else:
            raise BacktestError(f"{key} 公司行为后无法保留策略虚拟持仓归属")

    def apply_share_exchange(self, source_code: str, target_code: str, exchange_ratio: float,
                             target_total_quantity: int, fractional_cash: float,
                             trade_date: date,
                             target_sellable_quantity: int | None = None) -> None:
        """Apply a share exchange atomically across sleeve positions and cash."""
        staged = deepcopy(self)
        staged._apply_share_exchange_inplace(
            source_code, target_code, exchange_ratio, target_total_quantity,
            fractional_cash, trade_date, target_sellable_quantity,
        )
        self.__dict__.clear()
        self.__dict__.update(staged.__dict__)

    def _apply_share_exchange_inplace(
        self, source_code: str, target_code: str, exchange_ratio: float,
        target_total_quantity: int, fractional_cash: float, trade_date: date,
        target_sellable_quantity: int | None = None,
    ) -> None:
        """Move sleeve ownership across a share-only code exchange."""
        ratio = _require_ledger_real(exchange_ratio, "换股比例", minimum=1e-300)
        source_key = _require_ledger_code(source_code)
        target_key = _require_ledger_code(target_code)
        _require_ledger_date(trade_date)
        _require_ledger_real(fractional_cash, "fractional_cash")
        if source_key == target_key:
            raise ValueError("换股前后证券代码不能相同")
        if (isinstance(target_total_quantity, bool)
                or not isinstance(target_total_quantity, int)
                or target_total_quantity < 0
                or target_total_quantity > 2**63 - 1):
            raise ValueError("target_total_quantity 必须是非负整数")
        if target_sellable_quantity is not None and (
            isinstance(target_sellable_quantity, bool)
            or not isinstance(target_sellable_quantity, int)
            or target_sellable_quantity < 0
            or target_sellable_quantity > target_total_quantity
        ):
            raise ValueError("target_sellable_quantity 必须在 [0, target_total_quantity] 范围内")
        source_book = self._positions.get(source_key, {})
        realized_start = len(self.realized)
        if not source_book:
            if target_total_quantity > 0:
                raise BacktestError(f"{source_key} 换股后缺少策略虚拟持仓")
            return
        old_total_qty = sum(p.quantity for p in source_book.values())
        if old_total_qty > 2**63 - 1:
            raise BacktestError(f"{source_key} 策略合计持仓数量超过 int64 上限")
        exact_total = old_total_qty * ratio
        if not isfinite(exact_total) or exact_total > 2**63 - 1:
            raise BacktestError(f"{source_key} 换股后持仓数量超过 int64 上限")
        target_qty = target_total_quantity
        # A share-only exchange must deliver every whole-share entitlement.
        # Only the fractional remainder may be settled as cash-in-lieu; a
        # provider total below the integer entitlement would silently erase
        # whole shares from the portfolio.
        expected_target_qty = int(exact_total)
        if target_qty != expected_target_qty:
            raise BacktestError(
                "换股后的目标持仓数量与换股比例对应的整数股权益不一致："
                f"{target_qty} != {expected_target_qty}"
            )
        source_sellable = sum(pos.sellable_quantity for pos in source_book.values())
        if source_sellable > old_total_qty:
            raise BacktestError(f"{source_key} 策略可卖数量超过总持仓")
        if target_sellable_quantity is None:
            target_sellable = min(
                target_qty, int(source_sellable * ratio)
            )
        else:
            target_sellable = target_sellable_quantity
        if target_sellable > target_qty or target_sellable > 2**63 - 1:
            raise BacktestError("换股后目标可卖数量超过目标持仓/int64 范围")
        target_book_before = self._positions.get(target_key, {})
        target_existing_quantity = sum(pos.quantity for pos in target_book_before.values())
        target_existing_sellable = sum(
            pos.sellable_quantity for pos in target_book_before.values()
        )
        if (
            target_existing_quantity + target_qty > 2**63 - 1
            or target_existing_sellable + target_sellable > 2**63 - 1
            or target_existing_sellable + target_sellable
                > target_existing_quantity + target_qty
        ):
            raise BacktestError("换股后目标策略合计持仓/可卖数量超过 int64 或账务范围")
        self._positions.pop(source_key, None)
        # Preserve the provider-confirmed physical target total exactly. It may
        # differ from the sum of per-sleeve floored entitlements by a share.
        raw = {name: pos.quantity * ratio for name, pos in source_book.items()}
        allocation_raw = {
            name: target_qty * pos.quantity / old_total_qty
            for name, pos in source_book.items()
        }
        assigned = {name: int(value) for name, value in allocation_raw.items()}
        remainder = target_qty - sum(assigned.values())
        order = sorted(
            allocation_raw,
            key=lambda name: (
                allocation_raw[name] - assigned[name],
                allocation_raw[name], name,
            ),
            reverse=True,
        )
        for name in order[:remainder]:
            assigned[name] += 1
        # Allocate the physical T+1 sellable quantity by the source sleeves'
        # sellable ownership, independently from total share allocation.
        sellable_raw = {
            name: (target_sellable * pos.sellable_quantity / source_sellable)
            if source_sellable > 0 else 0.0
            for name, pos in source_book.items()
        }
        # A sleeve cannot receive sellable target shares when the largest-
        # remainder allocation assigned it no target shares. Cap the initial
        # floors and distribute the residual only into each sleeve's capacity.
        sellable_assigned = {
            name: min(assigned.get(name, 0), int(value))
            for name, value in sellable_raw.items()
        }
        sellable_remainder = target_sellable - sum(sellable_assigned.values())
        sellable_order = sorted(
            sellable_raw,
            key=lambda name: (
                sellable_raw[name] - int(sellable_raw[name]),
                assigned.get(name, 0),
                source_book[name].sellable_quantity,
                name,
            ),
            reverse=True,
        )
        for name in sellable_order:
            if sellable_remainder <= 0:
                break
            capacity = assigned.get(name, 0) - sellable_assigned[name]
            grant = min(capacity, sellable_remainder)
            sellable_assigned[name] += grant
            sellable_remainder -= grant
        if sellable_remainder:
            raise BacktestError(
                f"{source_key} 换股后策略可卖数量无法按目标持仓容量完整分配"
            )
        total_cost = sum(p.cost_basis for p in source_book.values())
        fractional = max(0.0, exact_total - target_qty)
        fractional_cost_total = total_cost * fractional / exact_total if exact_total > 0 else 0.0
        cash_total = _require_ledger_real(fractional_cash, "fractional_cash")
        if not all(isfinite(value) for value in (
            total_cost, fractional, fractional_cost_total,
        )):
            raise BacktestError("换股后策略成本/零碎股数量超出有限数值范围")
        target_book = self._positions.setdefault(target_key, {})
        names = sorted(source_book)
        raw_fraction_parts = {
            name: max(0.0, raw[name] - int(raw[name])) for name in names
        }
        raw_fraction_sum = sum(raw_fraction_parts.values())
        if raw_fraction_sum > 1e-10:
            fraction_weights = {
                name: raw_fraction_parts[name] / raw_fraction_sum
                for name in names
            }
        elif fractional > 1e-10:
            # A corporate-action source may report a target total that differs
            # from the sum of individually floored sleeve entitlements. Attribute
            # that aggregate cash-in-lieu by pre-exchange ownership, not to nobody.
            fraction_weights = {
                name: source_book[name].quantity / old_total_qty
                for name in names
            }
        else:
            fraction_weights = {name: 0.0 for name in names}
        positive_fraction_names = [name for name in names if fraction_weights[name] > 0]
        for name in names:
            pos = source_book[name]
            fractional_weight = fraction_weights[name]
            fractional_part = fractional * fractional_weight
            fraction_cost = fractional_cost_total * fractional_weight
            cash_part = cash_total * fractional_weight
            pnl_part = cash_part - fraction_cost
            new_cash = self.cash_by_strategy.get(name, 0.0) + cash_part
            new_qty = assigned.get(name, 0)
            transferred_cost = pos.cost_basis - fraction_cost
            target = target_book.get(name, _SleevePosition())
            new_target_quantity = target.quantity + new_qty
            new_target_sellable = (
                target.sellable_quantity + sellable_assigned.get(name, 0)
            )
            new_target_cost = target.cost_basis + transferred_cost
            if not all(isfinite(value) for value in (
                fractional_part, fraction_cost, cash_part, pnl_part,
                new_cash, transferred_cost, new_target_cost,
            )):
                raise BacktestError(f"{source_key}/{name} 换股现金/成本归因溢出")
            if (
                new_target_quantity > 2**63 - 1
                or new_target_sellable > 2**63 - 1
                or new_target_sellable > new_target_quantity
            ):
                raise BacktestError(f"{target_key}/{name} 换股后持仓/可卖数量超过 int64 范围")
            if fractional_part > 1e-10:
                self.realized.append({
                    "code": source_key, "target_code": target_key,
                    "strategy_name": name, "trade_date": trade_date.isoformat(),
                    "quantity": fractional_part, "cost_basis": fraction_cost,
                    "net_proceeds": cash_part, "realized_pnl": pnl_part,
                    "event_type": "share_exchange_fractional_cash",
                })
                self.cash_by_strategy[name] = new_cash
            if new_qty > 0:
                target_book[name] = _SleevePosition(
                    quantity=new_target_quantity,
                    sellable_quantity=new_target_sellable,
                    cost_basis=new_target_cost,
                )
        if positive_fraction_names:
            residue_cash = cash_total - sum(
                row["net_proceeds"] for row in self.realized[realized_start:]
                if row.get("event_type") == "share_exchange_fractional_cash"
            )
            if abs(residue_cash) > 1e-10:
                for row in reversed(self.realized):
                    if (row.get("event_type") == "share_exchange_fractional_cash"
                            and row.get("code") == source_key
                            and row.get("trade_date") == trade_date.isoformat()):
                        row["net_proceeds"] += residue_cash
                        row["realized_pnl"] += residue_cash
                        name = row["strategy_name"]
                        self.cash_by_strategy[name] = self.cash_by_strategy.get(name, 0.0) + residue_cash
                        break
        if target_book:
            self._positions[target_key] = target_book

    def roll_trade_day(self) -> None:
        """Release prior-session sleeve shares after validating the complete ledger."""
        quantities = {}
        for code, sleeves in self._positions.items():
            if not isinstance(code, str) or not code.strip() or not isinstance(sleeves, dict):
                raise BacktestError("策略 T+1 持仓代码或账本结构无效")
            aggregate = 0
            for name, position in sleeves.items():
                if not isinstance(name, str) or not name.strip():
                    raise BacktestError("策略 T+1 持仓策略名称无效")
                quantity = position.quantity
                sellable = position.sellable_quantity
                if (
                    isinstance(quantity, bool) or not isinstance(quantity, int)
                    or quantity <= 0 or quantity > 2**63 - 1
                    or isinstance(sellable, bool) or not isinstance(sellable, int)
                    or sellable < 0 or sellable > quantity
                    or sellable > 2**63 - 1
                ):
                    raise BacktestError(f"{code}/{name} T+1 持仓数量/可卖数量无效")
                aggregate += quantity
                if aggregate > 2**63 - 1:
                    raise BacktestError(f"{code} T+1 策略合计持仓数量超过 int64 上限")
                quantities[(code, name)] = quantity

        for (code, name), quantity in quantities.items():
            self._positions[code][name].sellable_quantity = quantity

    def export_state(self) -> dict:
        """Return a JSON-serializable checkpoint of the virtual strategy ledger."""
        return {
            "schema_version": 1,
            "cash_by_strategy": dict(sorted(self.cash_by_strategy.items())),
            "positions": self.snapshot(),
            "realized": [dict(row) for row in self.realized],
            "dividend_receivables_by_event": {
                event_id: dict(sorted(allocations.items()))
                for event_id, allocations in sorted(self.dividend_receivables_by_event.items())
            },
            "dividend_receivable_pay_dates": {
                event_id: pay_date.isoformat()
                for event_id, pay_date in sorted(self.dividend_receivable_pay_dates.items())
            },
            "settled_dividend_events": {
                event_id: settled_date.isoformat()
                for event_id, settled_date in sorted(self.settled_dividend_events.items())
            },
        }

    def restore_state(self, state: Mapping[str, Any]) -> None:
        """Restore a ledger checkpoint after strict structural and numeric validation."""
        if (not isinstance(state, Mapping) or isinstance(state.get("schema_version"), bool)
                or state.get("schema_version") != 1):
            raise BacktestError("策略账本快照版本无效或不受支持")
        def snapshot_real(value: Any, field_name: str, *, allow_negative: bool = False) -> float:
            try:
                return _require_ledger_real(value, field_name, allow_negative=allow_negative)
            except (TypeError, ValueError, OverflowError) as exc:
                raise BacktestError(f"策略账本快照数值字段无效：{field_name}") from exc

        def snapshot_name(value: Any, field_name: str) -> str:
            if not isinstance(value, str) or not value.strip():
                raise BacktestError(f"策略账本快照字段无效：{field_name}")
            return value.strip()

        cash_raw = state.get("cash_by_strategy")
        positions_raw = state.get("positions")
        realized_raw = state.get("realized")
        if not isinstance(cash_raw, Mapping) or not isinstance(positions_raw, list) or not isinstance(realized_raw, list):
            raise BacktestError("策略账本快照结构不完整")
        cash = {}
        for name, amount in cash_raw.items():
            key = snapshot_name(name, "strategy_name")
            if key in cash:
                raise BacktestError(f"策略账本快照策略名称重复：{key}")
            value = snapshot_real(amount, "cash", allow_negative=True)
            if value < -1e-8:
                raise BacktestError(
                    f"策略账本快照现金不能为负数：{key}"
                )
            cash[key] = max(0.0, value)
        positions = {}
        seen = set()
        for row in positions_raw:
            if not isinstance(row, Mapping):
                raise BacktestError("策略账本快照持仓记录格式无效")
            code = snapshot_name(row.get("code"), "code")
            name = snapshot_name(row.get("strategy_name"), "strategy_name")
            quantity = row.get("quantity")
            sellable = row.get("sellable_quantity")
            cost = snapshot_real(row.get("cost_basis"), "cost_basis")
            if (not code or not name or isinstance(quantity, bool) or not isinstance(quantity, int)
                    or isinstance(sellable, bool) or not isinstance(sellable, int)
                    or quantity <= 0 or quantity > 2**63 - 1
                    or sellable < 0 or sellable > quantity
                    or sellable > 2**63 - 1
                    or not isfinite(cost) or cost < -1e-8):
                raise BacktestError("策略账本快照持仓数量/成本无效")
            key = (code, name)
            if key in seen:
                raise BacktestError(f"策略账本快照存在重复持仓：{code}/{name}")
            seen.add(key)
            positions.setdefault(code, {})[name] = _SleevePosition(
                quantity=quantity, sellable_quantity=sellable, cost_basis=max(0.0, cost)
            )
            if name not in cash:
                raise BacktestError(f"策略账本快照持仓策略缺少现金账户：{name}")
        realized = []
        for row in realized_raw:
            if not isinstance(row, Mapping):
                raise BacktestError("策略账本快照成交归因记录无效")
            strategy_name = snapshot_name(
                row.get("strategy_name"), "strategy_name"
            )
            if strategy_name not in cash:
                raise BacktestError(
                    f"策略账本快照成交归因引用未知策略：{strategy_name}"
                )
            copied = dict(row)
            quantity = copied.get("quantity")
            event_type = copied.get("event_type")
            if event_type not in (
                None, "cash_dividend", "share_exchange_fractional_cash"
            ):
                raise BacktestError("策略账本快照成交归因事件类型无效")
            is_dividend = event_type == "cash_dividend"
            is_fractional_cash = event_type == "share_exchange_fractional_cash"
            if is_fractional_cash:
                if (
                    isinstance(quantity, bool)
                    or not isinstance(quantity, (int, float))
                    or not isfinite(float(quantity))
                    or float(quantity) <= 0
                    or float(quantity) > 2**63 - 1
                ):
                    raise BacktestError("公司行为零碎股现金归因数量无效")
            elif (
                isinstance(quantity, bool)
                or not isinstance(quantity, int)
                or quantity < 0
                or quantity > 2**63 - 1
                or (not is_dividend and quantity <= 0)
            ):
                raise BacktestError("策略账本快照成交归因数量无效")
            code = copied.get("code")
            if is_dividend:
                if code is not None and not isinstance(code, str):
                    raise BacktestError("策略股利归因证券代码无效")
            elif not isinstance(code, str) or not code.strip():
                raise BacktestError("策略成交归因证券代码无效")
            if is_fractional_cash:
                target_code = copied.get("target_code")
                if not isinstance(target_code, str) or not target_code.strip():
                    raise BacktestError("公司行为零碎股现金归因目标证券代码无效")
            trade_date = copied.get("trade_date")
            if not isinstance(trade_date, str):
                raise BacktestError("策略账本快照成交归因日期必须是 ISO 日期字符串")
            try:
                parsed_trade_date = date.fromisoformat(trade_date)
            except ValueError as exc:
                raise BacktestError("策略账本快照成交归因日期无效") from exc
            if parsed_trade_date.isoformat() != trade_date:
                raise BacktestError("策略账本快照成交归因日期格式无效")
            amounts = {}
            for field_name in ("cost_basis", "net_proceeds", "realized_pnl"):
                if field_name not in copied:
                    raise BacktestError(
                        f"策略账本快照成交归因缺少字段：{field_name}"
                    )
                amounts[field_name] = snapshot_real(
                    copied[field_name], field_name,
                    allow_negative=field_name in ("net_proceeds", "realized_pnl"),
                )
            if is_dividend and abs(amounts["cost_basis"]) > 1e-8:
                raise BacktestError("现金股利归因成本必须为零")
            if is_fractional_cash and amounts["cost_basis"] < -1e-8:
                raise BacktestError("公司行为零碎股现金归因成本不能为负数")
            expected_pnl = amounts["net_proceeds"] - amounts["cost_basis"]
            if abs(amounts["realized_pnl"] - expected_pnl) > max(
                0.02, abs(expected_pnl) * 1e-9
            ):
                raise BacktestError("策略成交归因损益与净收入/成本不一致")
            realized.append(copied)
        raw_receivables = state.get("dividend_receivables_by_event", {})
        if not isinstance(raw_receivables, Mapping):
            raise BacktestError("策略股利应收快照格式无效")
        receivables = {}
        for event_id, allocations in raw_receivables.items():
            key = snapshot_name(event_id, "dividend_event_id")
            if key in receivables or not isinstance(allocations, Mapping):
                raise BacktestError("策略股利应收事件编号/分配记录无效")
            clean = {}
            for name, amount in allocations.items():
                strategy = snapshot_name(name, "strategy_name")
                value = snapshot_real(amount, "dividend_receivable")
                if strategy not in cash or strategy in clean:
                    raise BacktestError("策略股利应收分配包含无效或重复策略")
                clean[strategy] = value
            receivables[key] = clean
        raw_pay_dates = state.get("dividend_receivable_pay_dates", {})
        if not isinstance(raw_pay_dates, Mapping):
            raise BacktestError("策略股利应收派息日期快照格式无效")
        pay_dates = {}
        for event_id, raw_date in raw_pay_dates.items():
            key = snapshot_name(event_id, "dividend_event_id")
            if not isinstance(raw_date, str):
                raise BacktestError("策略股利应收派息日期必须是 ISO 日期字符串")
            try:
                parsed = date.fromisoformat(raw_date)
            except ValueError as exc:
                raise BacktestError("策略股利应收派息日期无效") from exc
            if parsed.isoformat() != raw_date or key in pay_dates:
                raise BacktestError("策略股利应收派息日期事件编号无效或重复")
            pay_dates[key] = parsed
        if set(pay_dates) != set(receivables):
            raise BacktestError("策略股利应收与派息日期账本不一致")
        raw_settled = state.get("settled_dividend_events", {})
        if not isinstance(raw_settled, Mapping):
            raise BacktestError("策略已结算股利事件快照格式无效")
        settled_events = {}
        for event_id, raw_date in raw_settled.items():
            key = snapshot_name(event_id, "settled_dividend_event_id")
            if key in settled_events or key in receivables or not isinstance(raw_date, str):
                raise BacktestError("策略已结算股利事件编号/日期无效或与未结算事件重复")
            try:
                parsed = date.fromisoformat(raw_date)
            except ValueError as exc:
                raise BacktestError("策略已结算股利事件日期无效") from exc
            if parsed.isoformat() != raw_date:
                raise BacktestError("策略已结算股利事件日期格式无效")
            settled_events[key] = parsed
        self.cash_by_strategy = cash
        self._positions = positions
        self.realized = realized
        self.dividend_receivables_by_event = receivables
        self.dividend_receivable_pay_dates = pay_dates
        self.settled_dividend_events = settled_events

    def cash_snapshot(self) -> dict[str, float]:
        return dict(sorted(self.cash_by_strategy.items()))

    def equity_snapshot(self, prices: Mapping[str, float], trade_date: date) -> list[dict]:
        market_values = {name: 0.0 for name in self.cash_by_strategy}
        for code, sleeves in self._positions.items():
            price = prices.get(code)
            if price is None:
                continue
            value = float(price)
            if not isfinite(value) or value < 0:
                continue
            for name, pos in sleeves.items():
                contribution = pos.quantity * value
                total = market_values.get(name, 0.0) + contribution
                if not isfinite(contribution) or not isfinite(total):
                    raise BacktestError(
                        f"策略权益估值市值溢出：{code}/{name}"
                    )
                market_values[name] = total

        receivables_by_strategy = {name: 0.0 for name in self.cash_by_strategy}
        for allocations in self.dividend_receivables_by_event.values():
            for name, amount in allocations.items():
                value = float(amount)
                total = receivables_by_strategy.get(name, 0.0) + value
                if not isfinite(value) or value < 0 or not isfinite(total):
                    raise BacktestError(
                        f"策略权益估值股利应收无效或溢出：{name}"
                    )
                receivables_by_strategy[name] = total

        result = []
        for name, cash in sorted(self.cash_by_strategy.items()):
            receivables = receivables_by_strategy.get(name, 0.0)
            market_value = market_values.get(name, 0.0)
            equity = cash + receivables + market_value
            if (
                not isfinite(cash) or cash < -1e-8
                or not isfinite(equity)
            ):
                raise BacktestError(f"策略权益估值现金或总权益无效/溢出：{name}")
            result.append({
                "trade_date": trade_date.isoformat(),
                "strategy_name": name,
                "cash": cash,
                "dividend_receivables": receivables,
                "market_value": market_value,
                "equity": equity,
            })
        return result

    def snapshot(self) -> list[dict]:
        return [{"code": code, "strategy_name": name, "quantity": pos.quantity,
                 "sellable_quantity": pos.sellable_quantity,
                 "cost_basis": pos.cost_basis,
                 "average_cost": pos.cost_basis / pos.quantity if pos.quantity else 0.0}
                for code, sleeves in sorted(self._positions.items())
                for name, pos in sorted(sleeves.items())]


def build_strategy_attribution(realized: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Aggregate realized sleeve fills by strategy; partial fills are supported."""
    grouped: dict[str, dict[str, float]] = {}
    for row in realized:
        name = str(row.get("strategy_name", "")).strip()
        if not name:
            raise ValueError("归因记录缺少 strategy_name")
        item = grouped.setdefault(name, {"trade_count": 0, "quantity": 0,
                                         "cost_basis": 0.0, "net_proceeds": 0.0,
                                         "realized_pnl": 0.0, "cash_income": 0.0,
                                         "wins": 0, "losses": 0})
        pnl = float(row["realized_pnl"])
        is_income = row.get("event_type") == "cash_dividend"
        if not is_income:
            item["trade_count"] += 1
            item["quantity"] += float(row["quantity"])
        else:
            item["cash_income"] += float(row["net_proceeds"])
        item["cost_basis"] += float(row["cost_basis"])
        item["net_proceeds"] += float(row["net_proceeds"])
        item["realized_pnl"] += pnl
        if not is_income:
            item["wins"] += int(pnl > 0)
            item["losses"] += int(pnl < 0)
    result = []
    for name, item in sorted(grouped.items()):
        count = item["trade_count"]
        result.append({"strategy_name": name, **item,
                       "win_rate": item["wins"] / count if count else None,
                       "return_on_cost": item["realized_pnl"] / item["cost_basis"]
                       if item["cost_basis"] else None})
    return result


def allocate_capped_lots(quantity: int, allocations: Mapping[str, float],
                         capacities: Mapping[str, int], lot_size: int = 100) -> dict[str, int]:
    """Allocate a requested buy quantity by weights without exceeding sleeve budgets."""
    if (
        isinstance(quantity, bool) or not isinstance(quantity, int)
        or quantity < 0 or quantity > 2**63 - 1
    ):
        raise ValueError("quantity 必须是 int64 范围内的非负整数")
    if (
        isinstance(lot_size, bool) or not isinstance(lot_size, int)
        or lot_size <= 0 or lot_size > 2**63 - 1
    ):
        raise ValueError("lot_size 必须是 int64 范围内的正整数")
    weights = StrategySleeveLedger._normalize_allocations(allocations)
    caps = {}
    for name in weights:
        cap = capacities.get(name, 0)
        if (
            isinstance(cap, bool) or not isinstance(cap, int)
            or cap < 0 or cap > 2**63 - 1
        ):
            raise ValueError(f"{name} 的 capacity 必须是 int64 范围内的非负整数")
        caps[name] = cap // lot_size
    requested_lots = quantity // lot_size
    result = {name: 0 for name in weights}
    remaining = min(requested_lots, sum(caps.values()))
    active = {name for name, cap in caps.items() if cap > 0}
    while remaining > 0 and active:
        weight_sum = sum(weights[name] for name in active)
        raw = {name: remaining * weights[name] / weight_sum for name in active}
        progressed = 0
        for name in sorted(active):
            base = int(raw[name])
            grant = min(base, caps[name] - result[name])
            if grant > 0:
                result[name] += grant
                progressed += grant
        remaining -= progressed
        active = {name for name in active if result[name] < caps[name]}
        if remaining <= 0 or not active:
            break
        order = sorted(active, key=lambda n: (raw.get(n, 0) - int(raw.get(n, 0)),
                                               weights[n], n), reverse=True)
        if not progressed:
            # No full weighted allocation fits; distribute one lot at a time.
            for name in order:
                if remaining <= 0:
                    break
                if result[name] < caps[name]:
                    result[name] += 1
                    remaining -= 1
        else:
            # Recompute with the reduced remainder on the next pass.
            continue
    return {name: lots * lot_size for name, lots in result.items() if lots > 0}


def build_strategy_equity_summary(daily_equity: Iterable[Mapping[str, Any]],
                                  initial_cash_by_strategy: Mapping[str, float]) -> list[dict]:
    """Summarize per-strategy virtual equity curves and returns."""
    for strategy_name, raw_initial in initial_cash_by_strategy.items():
        try:
            initial_value = float(raw_initial)
        except (TypeError, ValueError, OverflowError):
            raise BacktestError(f"策略初始资金无效：{strategy_name}") from None
        if not isfinite(initial_value) or initial_value < 0:
            raise BacktestError(f"策略初始资金无效或溢出：{strategy_name}")
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in daily_equity:
        name = row.get("strategy_name")
        if not isinstance(name, str) or not name.strip():
            raise BacktestError("策略权益记录缺少有效 strategy_name")
        grouped.setdefault(name.strip(), []).append(row)
    result = []
    for name, rows in sorted(grouped.items()):
        try:
            initial = float(initial_cash_by_strategy.get(name, 0.0))
        except (TypeError, ValueError, OverflowError):
            raise BacktestError(f"策略初始资金无效：{name}") from None
        if not isfinite(initial) or initial < 0:
            raise BacktestError(f"策略初始资金无效或溢出：{name}")
        normalized_rows = []
        for row in rows:
            try:
                values = {
                    key: float(row.get(key, 0.0))
                    for key in ("equity", "cash", "market_value", "dividend_receivables")
                }
            except (TypeError, ValueError, OverflowError):
                raise BacktestError(f"策略权益快照数值无效：{name}") from None
            if any(not isfinite(value) or value < -1e-8 for value in values.values()):
                raise BacktestError(f"策略权益快照数值无效或溢出：{name}")
            normalized_rows.append((row, values))
        normalized_rows.sort(key=lambda item: item[0]["trade_date"])
        final = normalized_rows[-1][1]["equity"] if normalized_rows else initial
        peak = initial
        max_drawdown = 0.0
        for _row, values in normalized_rows:
            equity = values["equity"]
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - equity) / peak)
        rows = [item[0] for item in normalized_rows]
        result.append({
            "strategy_name": name,
            "initial_capital": initial,
            "final_equity": final,
            "total_return": final / initial - 1.0 if initial > 0 else None,
            "max_drawdown": max_drawdown,
            "final_cash": float(rows[-1]["cash"]) if rows else initial,
            "final_dividend_receivables": (
                float(rows[-1].get("dividend_receivables", 0.0)) if rows else 0.0
            ),
            "final_market_value": float(rows[-1]["market_value"]) if rows else 0.0,
        })
    return result
