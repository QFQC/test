from dataclasses import asdict
from datetime import date, datetime
from math import isfinite
from numbers import Integral, Real

from .models import Position, Fill


def _require_action_code(value, field_name="证券代码"):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name}必须是非空字符串")
    return value.strip()


def _require_action_date(value, field_name="公司行为日期"):
    if type(value) is not date:
        raise ValueError(f"{field_name}必须是纯 date（纯日期）")
    return value


def _require_action_number(value, field_name, *, minimum=None, maximum=None,
                           minimum_inclusive=True, maximum_inclusive=True):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{field_name}必须是有限数值")
    try:
        normalized = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{field_name}必须是有限数值") from exc
    if not isfinite(normalized):
        raise ValueError(f"{field_name}必须是有限数值")
    if minimum is not None and (
        normalized < minimum if minimum_inclusive else normalized <= minimum
    ):
        raise ValueError(f"{field_name}超出允许范围")
    if maximum is not None and (
        normalized > maximum if maximum_inclusive else normalized >= maximum
    ):
        raise ValueError(f"{field_name}超出允许范围")
    return normalized


def _require_action_quantity(value, field_name, *, allow_zero=True):
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise ValueError(f"{field_name}必须是非负整数")
    normalized = int(value)
    if normalized < 0 or normalized > 2**63 - 1 or (
        not allow_zero and normalized == 0
    ):
        raise ValueError(f"{field_name}超出允许范围")
    return normalized


class Portfolio:
    def __init__(self, initial_cash: float):
        normalized_cash = _require_action_number(
            initial_cash, "初始资金", minimum=0, minimum_inclusive=False
        )
        self.initial_cash = normalized_cash
        self.cash = normalized_cash
        self.positions: dict[str, Position] = {}
        self.realized_trades: list[dict] = []
        self.dividend_receivables: dict[str, dict] = {}

    @staticmethod
    def _validated_fill(fill: Fill) -> tuple[str, int, float, float, float, float]:
        if not isinstance(fill, Fill):
            raise ValueError("成交记录类型无效")
        code = _require_action_code(fill.code, "成交证券代码")
        quantity = _require_action_quantity(fill.quantity, "成交数量", allow_zero=False)
        _require_action_date(fill.trade_date, "成交日期")
        price = _require_action_number(fill.price, "成交价格", minimum=0, minimum_inclusive=False)
        gross = _require_action_number(fill.gross_amount, "成交金额", minimum=0)
        commission = _require_action_number(fill.commission, "佣金", minimum=0)
        stamp = _require_action_number(fill.stamp_duty, "印花税", minimum=0)
        transfer = _require_action_number(fill.transfer_fee, "过户费", minimum=0)
        slippage = _require_action_number(fill.slippage, "成交滑点", minimum=0)
        net_cash = _require_action_number(fill.net_cash_change, "成交现金变动")
        if fill.side not in ("buy", "sell"):
            raise ValueError("成交方向无效")
        expected_gross = price * quantity
        expected_net = (
            -(gross + commission + stamp + transfer)
            if fill.side == "buy" else gross - commission - stamp - transfer
        )
        if (
            not isfinite(expected_gross)
            or abs(gross - expected_gross) > max(0.01, expected_gross * 1e-10)
            or not isfinite(expected_net)
            or abs(net_cash - expected_net) > max(0.02, abs(expected_net) * 1e-10)
        ):
            raise ValueError("成交金额/现金变动与成交明细不一致")
        return code, quantity, price, gross, commission, stamp + transfer

    def apply_buy(self, fill: Fill):
        code, quantity, price, gross, commission, transfer = self._validated_fill(fill)
        pos = self.positions.get(code)
        old_quantity = pos.quantity if pos is not None else 0
        pending_quantity = pos.pending_bonus_quantity if pos is not None else 0
        old_cost = pos.average_cost if pos is not None else 0.0
        old_economic_quantity = old_quantity + pending_quantity
        new_quantity = old_quantity + quantity
        new_economic_quantity = old_economic_quantity + quantity
        if (
            old_quantity < 0 or old_quantity > 2**63 - 1
            or pending_quantity < 0 or pending_quantity > 2**63 - 1
            or old_economic_quantity > 2**63 - 1
            or new_quantity > 2**63 - 1
            or new_economic_quantity > 2**63 - 1
        ):
            raise ValueError("买入成交后持仓数量超过 int64 上限")
        total_cost = gross + commission + transfer
        new_average_cost = (
            (old_cost * old_economic_quantity + total_cost) / new_economic_quantity
        )
        new_cash = self.cash + fill.net_cash_change
        if not all(isfinite(value) for value in (
            total_cost, new_average_cost, new_cash
        )) or new_cash < -1e-7:
            raise ValueError("买入成交后现金/持仓成本无效")
        if pos is None:
            pos = Position(code=code)
            self.positions[code] = pos
        was_flat = pos.quantity == 0
        pos.average_cost = new_average_cost
        pos.quantity = new_quantity
        if was_flat or pos.buy_date is None:
            pos.buy_date = fill.trade_date
        pos.entry_attributions.append({
            "order_id": fill.order_id, "trade_date": fill.trade_date.isoformat(),
            "quantity": quantity, "remaining_quantity": quantity,
            "price": price, "gross_amount": gross,
            "commission": commission, "stamp_duty": fill.stamp_duty,
            "transfer_fee": transfer, "slippage": fill.slippage,
            "remaining_cost_basis": total_cost,
            "attribution": dict(fill.attribution or {}),
        })
        pos.last_price = price
        pos.last_price_date = fill.trade_date
        pos.stale_sessions = 0
        pos.valuation_status = "fresh"
        self.cash = new_cash

    def apply_sell(self, fill: Fill):
        code, quantity, price, gross, commission, fee_tail = self._validated_fill(fill)
        stamp = _require_action_number(fill.stamp_duty, "印花税", minimum=0)
        transfer = _require_action_number(fill.transfer_fee, "过户费", minimum=0)
        pos = self.positions.get(code)
        if pos is None:
            raise ValueError("卖出数量超过可卖持仓")
        position_quantity = _require_action_quantity(
            pos.quantity, "持仓数量", allow_zero=False
        )
        sellable_quantity = _require_action_quantity(
            pos.sellable_quantity, "可卖持仓数量"
        )
        pending_quantity = _require_action_quantity(
            pos.pending_bonus_quantity, "待到账股份数量"
        )
        if sellable_quantity > position_quantity:
            raise ValueError("可卖持仓数量不能超过实际持仓数量")
        if position_quantity + pending_quantity > 2**63 - 1:
            raise ValueError("卖出前经济持仓数量超过 int64 上限")
        if quantity > sellable_quantity or quantity > position_quantity:
            raise ValueError("卖出数量超过可卖持仓")
        average_cost = _require_action_number(
            pos.average_cost, "持仓平均成本", minimum=0
        )
        last_price = _require_action_number(
            pos.last_price, "持仓最新价格", minimum=0
        )
        cost_basis = average_cost * quantity
        net_proceeds = gross - commission - stamp - transfer
        new_cash = self.cash + fill.net_cash_change
        new_quantity = position_quantity - quantity
        new_sellable = sellable_quantity - quantity
        new_economic_quantity = new_quantity + pending_quantity
        if new_economic_quantity > 2**63 - 1:
            raise ValueError("卖出后经济持仓数量超过 int64 上限")
        new_market_value = new_economic_quantity * last_price
        pnl = net_proceeds - cost_basis
        realized_return = net_proceeds / cost_basis - 1 if cost_basis else None
        if not all(isfinite(value) for value in (
            cost_basis, net_proceeds, new_cash, new_market_value, pnl
        )) or (realized_return is not None and not isfinite(realized_return)):
            raise ValueError("卖出成交后现金/成本/损益无效")
        source_lots = [dict(item) for item in pos.entry_attributions]
        lot_total = 0
        for lot in source_lots:
            raw_quantity = lot.get("remaining_quantity", lot.get("quantity"))
            if isinstance(raw_quantity, bool) or not isinstance(raw_quantity, int) or raw_quantity < 0 or raw_quantity > 2**63 - 1:
                raise ValueError("买入归因批次剩余数量无效")
            raw_cost = lot.get("remaining_cost_basis")
            if raw_cost is None:
                raw_cost = (
                    float(lot.get("gross_amount", 0))
                    + float(lot.get("commission", 0))
                    + float(lot.get("transfer_fee", 0))
                )
            lot["remaining_quantity"] = raw_quantity
            lot["remaining_cost_basis"] = _require_action_number(raw_cost, "买入归因剩余成本", minimum=0)
            lot_total += raw_quantity
        lot_allocations = []
        attribution_status = "available"
        attribution_reason = None
        if lot_total != position_quantity or not source_lots:
            attribution_status = "unavailable"
            attribution_reason = "acquisition_lots_do_not_reconcile_to_position_quantity"
        else:
            remaining_to_allocate = quantity
            remaining_proceeds = net_proceeds
            for lot in source_lots:
                available = lot["remaining_quantity"]
                if available <= 0 or remaining_to_allocate <= 0:
                    continue
                allocated_quantity = min(available, remaining_to_allocate)
                allocated_cost = lot["remaining_cost_basis"] if allocated_quantity == available else lot["remaining_cost_basis"] * allocated_quantity / available
                allocated_proceeds = remaining_proceeds if allocated_quantity == remaining_to_allocate else net_proceeds * allocated_quantity / quantity
                attribution = lot.get("attribution")
                lot_allocations.append({
                    "buy_order_id": lot.get("order_id"),
                    "buy_date": lot.get("trade_date"),
                    "buy_price": lot.get("price"),
                    "buy_quantity": allocated_quantity,
                    "entry_cost_basis": allocated_cost,
                    "entry_attribution": dict(attribution) if isinstance(attribution, dict) else {},
                    "sell_order_id": fill.order_id,
                    "sell_date": fill.trade_date.isoformat(),
                    "sell_price": price,
                    "allocated_net_proceeds": allocated_proceeds,
                    "allocated_pnl": allocated_proceeds - allocated_cost,
                    "exit_attribution": dict(fill.attribution or {}),
                })
                lot["remaining_quantity"] = available - allocated_quantity
                lot["remaining_cost_basis"] = max(0.0, lot["remaining_cost_basis"] - allocated_cost)
                remaining_to_allocate -= allocated_quantity
                remaining_proceeds -= allocated_proceeds
            if remaining_to_allocate != 0:
                attribution_status = "unavailable"
                attribution_reason = "fifo_acquisition_lot_quantity_shortfall"
                lot_allocations = []
        record = {
            "code": code, "buy_date": pos.buy_date.isoformat() if pos.buy_date else None,
            "sell_date": fill.trade_date.isoformat(), "quantity": quantity,
            "cost_basis": cost_basis, "net_proceeds": net_proceeds, "pnl": pnl,
            "return": realized_return, "exit_type": "market_sell",
            "buy_order_refs": list(pos.entry_attributions),
            "entry_lot_allocations": lot_allocations,
            "trade_attribution_status": attribution_status,
            "trade_attribution_unavailable_reason": attribution_reason,
            "sell_order_id": fill.order_id, "sell_price": price,
            "gross_proceeds": gross, "commission": commission,
            "stamp_duty": stamp, "transfer_fee": transfer,
            "slippage": fill.slippage, "exit_attribution": dict(fill.attribution or {}),
        }
        self.realized_trades.append(record)
        if attribution_status == "available":
            pos.entry_attributions = source_lots
        pos.quantity = new_quantity
        pos.sellable_quantity = new_sellable
        self.cash = new_cash
        if pos.quantity == 0 and pos.pending_bonus_quantity == 0:
            self.positions.pop(code, None)
        else:
            pos.market_value = new_market_value

    def roll_trade_day(self):
        # Validate every holding first so a corrupt later record cannot leave
        # earlier positions rolled into the next T+1 session.
        quantities = {}
        for code, pos in self.positions.items():
            quantity = _require_action_quantity(
                pos.quantity, f"{code} 持仓数量"
            )
            pending = _require_action_quantity(
                pos.pending_bonus_quantity, f"{code} 待到账股份数量"
            )
            if quantity + pending > 2**63 - 1:
                raise ValueError(f"{code} 经济持仓数量超过 int64 上限")
            sellable = _require_action_quantity(
                pos.sellable_quantity, f"{code} 可卖持仓数量"
            )
            if sellable > quantity:
                raise ValueError(f"{code} 可卖持仓数量超过实际持仓数量")
            quantities[code] = quantity

        for code, quantity in quantities.items():
            self.positions[code].sellable_quantity = quantity

    def mark_to_market(self, prices: dict[str, float], trade_date=None, statuses=None):
        if not isinstance(prices, dict):
            raise ValueError("估值价格必须是字典")
        if statuses is None:
            statuses = {}
        if not isinstance(statuses, dict):
            raise ValueError("证券状态必须是字典")
        if trade_date is not None:
            _require_action_date(trade_date, "估值日期")

        # Validate and calculate the complete valuation before mutating any
        # position. A bad quote must never leave half the portfolio revalued.
        updates = {}
        market_value = 0.0
        for code, pos in self.positions.items():
            raw_price = prices.get(code)
            price = None if raw_price is None else _require_action_number(
                raw_price, f"{code} 估值价格", minimum=0
            )
            status = statuses.get(code)
            if status not in (None, "active", "suspended", "delisted", "unknown"):
                raise ValueError(f"{code} 历史证券状态无效")
            if price is not None and price > 0:
                last_price = price
                last_price_date = trade_date
                stale_sessions = 0
                valuation_status = "delisted" if status == "delisted" else "fresh"
            else:
                last_price = _require_action_number(
                    pos.last_price, f"{code} 上次估值价格", minimum=0
                )
                last_price_date = pos.last_price_date
                stale_sessions = _require_action_quantity(
                    pos.stale_sessions, f"{code} stale_sessions"
                ) + 1
                if stale_sessions > 2**63 - 1:
                    raise ValueError(f"{code} stale_sessions 超过 int64 上限")
                valuation_status = (
                    status if status in ("suspended", "delisted", "unknown")
                    else "stale"
                )
            quantity = _require_action_quantity(pos.quantity, f"{code} 持仓数量")
            pending = _require_action_quantity(
                pos.pending_bonus_quantity, f"{code} 待到账股份数量"
            )
            economic_quantity = quantity + pending
            if economic_quantity > 2**63 - 1:
                raise ValueError(f"{code} 经济持仓数量超过 int64 上限")
            value = economic_quantity * last_price
            if not isfinite(value):
                raise ValueError(f"{code} 持仓市值超出有限数值范围")
            market_value += value
            if not isfinite(market_value):
                raise ValueError("组合持仓总市值超出有限数值范围")
            updates[code] = (
                last_price, last_price_date, stale_sessions,
                valuation_status, value,
            )

        receivables = _require_action_number(
            self.total_dividend_receivables, "股息应收款", minimum=0
        )
        cash = _require_action_number(self.cash, "组合现金")
        equity = cash + receivables + market_value
        if not isfinite(equity):
            raise ValueError("组合总资产超出有限数值范围")

        for code, values in updates.items():
            pos = self.positions[code]
            (
                pos.last_price, pos.last_price_date, pos.stale_sessions,
                pos.valuation_status, pos.market_value,
            ) = values
        return {
            "cash": cash,
            "dividend_receivables": receivables,
            "market_value": market_value,
            "equity": equity,
            "position_count": len(self.positions),
        }

    def snapshot(self):
        return [asdict(p) for p in self.positions.values()]

    def export_state(self) -> dict:
        """Export the physical account ledger as JSON-compatible data."""
        from dataclasses import asdict
        def encode(value):
            return value.isoformat() if hasattr(value, "isoformat") else value
        positions = []
        for position in self.positions.values():
            row = asdict(position)
            for key, value in list(row.items()):
                row[key] = encode(value)
            positions.append(row)
        realized = []
        for row in self.realized_trades:
            realized.append({k: encode(v) for k, v in row.items()})
        return {
            "schema_version": 1,
            "initial_cash": float(self.initial_cash),
            "cash": float(self.cash),
            "positions": positions,
            "realized_trades": realized,
            "dividend_receivables": {
                key: dict(value) for key, value in sorted(self.dividend_receivables.items())
            },
        }

    def restore_state(self, state: dict) -> None:
        """Restore physical account state after validating all records."""
        from datetime import date
        from math import isfinite
        if (
            not isinstance(state, dict)
            or isinstance(state.get("schema_version"), bool)
            or state.get("schema_version") != 1
        ):
            raise ValueError("Portfolio 快照版本无效或不受支持")
        def snapshot_number(name, value, *, minimum=None):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Portfolio 快照数值字段无效：{name}")
            normalized = float(value)
            if not isfinite(normalized) or (minimum is not None and normalized < minimum):
                raise ValueError(f"Portfolio 快照数值字段无效：{name}")
            return normalized

        initial_cash = snapshot_number("initial_cash", state.get("initial_cash"))
        cash = snapshot_number("cash", state.get("cash"))
        if initial_cash <= 0 or cash < -1e-7:
            raise ValueError("Portfolio 快照现金字段无效")
        rows = state.get("positions")
        realized = state.get("realized_trades")
        if not isinstance(rows, list) or not isinstance(realized, list):
            raise ValueError("Portfolio 快照结构不完整")
        restored = {}
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Portfolio 持仓记录格式无效")
            raw_code = row.get("code")
            if not isinstance(raw_code, str) or not raw_code.strip():
                raise ValueError("Portfolio 快照证券代码必须是非空字符串")
            code = raw_code.strip()
            qty, sellable = row.get("quantity"), row.get("sellable_quantity")
            pending_bonus = row.get("pending_bonus_quantity", 0)
            cost = snapshot_number("average_cost", row.get("average_cost"), minimum=0)
            last = snapshot_number("last_price", row.get("last_price"), minimum=0)
            market_value = snapshot_number("market_value", row.get("market_value"), minimum=0)
            stale_sessions = row.get("stale_sessions", 0)
            valuation_status = row.get("valuation_status", "fresh")
            if (not code or code in restored or isinstance(qty, bool) or not isinstance(qty, int)
                    or isinstance(sellable, bool) or not isinstance(sellable, int)
                    or isinstance(pending_bonus, bool) or not isinstance(pending_bonus, int)
                    or qty <= 0 or qty > 2**63 - 1
                    or sellable < 0 or sellable > qty or sellable > 2**63 - 1
                    or pending_bonus < 0 or pending_bonus > 2**63 - 1
                    or qty + pending_bonus > 2**63 - 1
                    or isinstance(stale_sessions, bool) or not isinstance(stale_sessions, int)
                    or stale_sessions < 0 or stale_sessions > 2**63 - 1
                    or valuation_status not in (
                        "fresh", "stale", "suspended", "delisted", "unknown",
                        "corporate_action_estimate",
                    )):
                raise ValueError("Portfolio 快照持仓数量/价格/成本无效")
            def snapshot_date(field_name):
                raw_date = row.get(field_name)
                if raw_date is None:
                    return None
                if not isinstance(raw_date, str):
                    raise ValueError(f"Portfolio 快照日期字段无效：{field_name}")
                try:
                    parsed = date.fromisoformat(raw_date)
                except ValueError as exc:
                    raise ValueError(f"Portfolio 快照日期字段无效：{field_name}") from exc
                if parsed.isoformat() != raw_date:
                    raise ValueError(f"Portfolio 快照日期字段必须为 ISO 日期：{field_name}")
                return parsed

            buy_date = snapshot_date("buy_date")
            price_date = snapshot_date("last_price_date")
            raw_entry_attributions = row.get("entry_attributions", [])
            if (not isinstance(raw_entry_attributions, list)
                    or any(not isinstance(item, dict) for item in raw_entry_attributions)):
                raise ValueError("Portfolio 快照买入归因批次格式无效")
            normalized_entry_attributions = []
            for lot in raw_entry_attributions:
                normalized_lot = dict(lot)
                remaining = normalized_lot.get("remaining_quantity")
                if remaining is not None and (
                    isinstance(remaining, bool) or not isinstance(remaining, int)
                    or remaining < 0 or remaining > 2**63 - 1
                ):
                    raise ValueError("Portfolio 快照买入归因剩余数量无效")
                remaining_cost = normalized_lot.get("remaining_cost_basis")
                if remaining_cost is not None:
                    normalized_lot["remaining_cost_basis"] = snapshot_number(
                        "entry_attribution.remaining_cost_basis", remaining_cost, minimum=0
                    )
                normalized_entry_attributions.append(normalized_lot)
            restored[code] = Position(
                code=code, quantity=qty, sellable_quantity=sellable,
                average_cost=cost, last_price=last, market_value=market_value,
                pending_bonus_quantity=pending_bonus,
                buy_date=buy_date, last_price_date=price_date,
                stale_sessions=stale_sessions,
                valuation_status=valuation_status,
                entry_attributions=normalized_entry_attributions,
            )
        if any(not isinstance(row, dict) for row in realized):
            raise ValueError("Portfolio 已实现交易记录格式无效")
        restored_realized = []
        for index, row in enumerate(realized):
            raw_code = row.get("code")
            if not isinstance(raw_code, str) or not raw_code.strip():
                raise ValueError(f"Portfolio 已实现交易记录证券代码无效：{index}")
            code = raw_code.strip()
            quantity = row.get("quantity")
            if (
                isinstance(quantity, bool) or not isinstance(quantity, int)
                or quantity <= 0 or quantity > 2**63 - 1
            ):
                raise ValueError(f"Portfolio 已实现交易记录数量无效：{index}")
            def realized_date(field_name, *, optional=False):
                raw_value = row.get(field_name)
                if optional and raw_value is None:
                    return None
                if not isinstance(raw_value, str):
                    raise ValueError(
                        f"Portfolio 已实现交易记录日期字段无效：{field_name}"
                    )
                try:
                    parsed = date.fromisoformat(raw_value)
                except ValueError as exc:
                    raise ValueError(
                        f"Portfolio 已实现交易记录日期字段无效：{field_name}"
                    ) from exc
                if parsed.isoformat() != raw_value:
                    raise ValueError(
                        f"Portfolio 已实现交易记录日期必须为 ISO 日期：{field_name}"
                    )
                return parsed
            buy_date = realized_date("buy_date", optional=True)
            sell_date = realized_date("sell_date")
            if buy_date is not None and sell_date < buy_date:
                raise ValueError("Portfolio 已实现交易记录卖出日期早于买入日期")
            cost_basis = snapshot_number(
                "realized.cost_basis", row.get("cost_basis"), minimum=0
            )
            # A very small gross sale can legitimately have negative net
            # proceeds when minimum commission exceeds sale value.
            net_proceeds = snapshot_number(
                "realized.net_proceeds", row.get("net_proceeds")
            )
            pnl = snapshot_number("realized.pnl", row.get("pnl"))
            expected_pnl = net_proceeds - cost_basis
            if abs(pnl - expected_pnl) > max(0.02, abs(expected_pnl) * 1e-9):
                raise ValueError("Portfolio 已实现交易记录损益与成本/收入不一致")
            raw_return = row.get("return")
            if raw_return is None:
                if cost_basis > 1e-12:
                    raise ValueError("Portfolio 已实现交易记录收益率缺失")
            else:
                realized_return = snapshot_number("realized.return", raw_return)
                if cost_basis <= 1e-12:
                    raise ValueError("零成本已实现交易记录收益率必须为空")
                expected_return = net_proceeds / cost_basis - 1.0
                if abs(realized_return - expected_return) > max(
                    1e-8, abs(expected_return) * 1e-8
                ):
                    raise ValueError("Portfolio 已实现交易记录收益率与成本/收入不一致")
            exit_type = row.get("exit_type")
            if exit_type not in ("market_sell", "delisting_cash_settlement"):
                raise ValueError("Portfolio 已实现交易记录退出类型无效")
            restored_realized.append(dict(row))
        raw_receivables = state.get("dividend_receivables", {})
        if not isinstance(raw_receivables, dict):
            raise ValueError("Portfolio 股利应收账款快照格式无效")
        receivables = {}
        for event_id, row in raw_receivables.items():
            if not isinstance(event_id, str) or not event_id.strip() or not isinstance(row, dict):
                raise ValueError("Portfolio 股利应收账款事件编号/记录无效")
            key = event_id.strip()
            if key in receivables:
                raise ValueError("Portfolio 股利应收账款事件编号规范化后重复")
            raw_code = row.get("code")
            if not isinstance(raw_code, str) or not raw_code.strip():
                raise ValueError("Portfolio 股利应收账款证券代码无效")
            code = raw_code.strip()
            amount = snapshot_number("dividend_receivable.amount", row.get("amount", 0.0), minimum=0)
            raw_pay_date = row.get("pay_date")
            if not isinstance(raw_pay_date, str):
                raise ValueError("Portfolio 股利应收账款派息日期必须是 ISO 日期字符串")
            try:
                pay_date = date.fromisoformat(raw_pay_date)
            except ValueError as exc:
                raise ValueError("Portfolio 股利应收账款派息日期无效") from exc
            if pay_date.isoformat() != raw_pay_date:
                raise ValueError("Portfolio 股利应收账款派息日期必须是 ISO 日期字符串")
            receivables[key] = {
                "code": code, "amount": amount, "pay_date": pay_date.isoformat()
            }
        self.initial_cash = initial_cash
        self.cash = cash
        self.positions = restored
        self.realized_trades = restored_realized
        self.dividend_receivables = receivables

    def accrue_cash_dividend(
        self, event_id: str, code: str, eligible_quantity: int,
        cash_per_share: float, tax_rate: float, pay_date,
    ) -> float:
        """Recognize a record-date dividend right as a non-cash asset."""
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("现金分红应收事件编号必须是非空字符串")
        key = event_id.strip()
        security_code = _require_action_code(code)
        quantity = _require_action_quantity(eligible_quantity, "现金分红应收数量")
        gross_rate = _require_action_number(cash_per_share, "每股现金分红", minimum=0)
        tax = _require_action_number(tax_rate, "现金分红税率", minimum=0, maximum=1)
        _require_action_date(pay_date, "现金分红派息日期")
        if key in self.dividend_receivables:
            raise ValueError("现金分红应收事件编号不得重复")
        amount = quantity * gross_rate * (1.0 - tax)
        if not isfinite(amount) or amount < 0:
            raise ValueError("现金分红应收金额无效")
        self.dividend_receivables[key] = {
            "code": security_code, "amount": amount,
            "pay_date": pay_date.isoformat(),
        }
        return amount

    def settle_cash_dividend(self, event_id: str, trade_date) -> float:
        """Convert a recognized dividend receivable into cash on its pay date."""
        _require_action_date(trade_date, "现金分红结算日期")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("现金分红应收事件编号必须是非空字符串")
        key = event_id.strip()
        item = self.dividend_receivables.get(key)
        if item is None:
            raise ValueError(f"找不到现金分红应收记录：{key}")
        if trade_date.isoformat() < item["pay_date"]:
            raise ValueError(f"现金分红尚未到派息日：{key}")
        amount = float(item["amount"])
        new_cash = self.cash + amount
        if not isfinite(new_cash):
            raise ValueError("现金分红结算后现金超出有限数值范围")
        self.cash = new_cash
        self.dividend_receivables.pop(key)
        return amount

    @property
    def total_dividend_receivables(self) -> float:
        return sum(float(row["amount"]) for row in self.dividend_receivables.values())

    def apply_cash_dividend(self, code: str, eligible_quantity: int, cash_per_share: float):
        _require_action_code(code)
        quantity = _require_action_quantity(eligible_quantity, "现金分红权益数量")
        rate = _require_action_number(cash_per_share, "每股现金分红", minimum=0)
        if quantity == 0 or rate == 0:
            return 0.0
        amount = quantity * rate
        if not isfinite(amount) or not isfinite(self.cash + amount):
            raise ValueError("现金分红金额/结算后现金超出有限数值范围")
        self.cash += amount
        return amount

    def apply_bonus_shares(self, code: str, eligible_quantity: int, share_ratio: float,
                           trade_date, *, sellable: bool = True):
        """Apply the economic share entitlement; pending shares stay non-sellable until credit."""
        code = _require_action_code(code)
        quantity = _require_action_quantity(eligible_quantity, "送转股权益数量")
        ratio = _require_action_number(share_ratio, "送转股比例", minimum=0)
        _require_action_date(trade_date, "送转股生效日期")
        if quantity == 0 or ratio == 0:
            return 0
        if not isinstance(sellable, bool):
            raise ValueError("sellable 必须是布尔值")
        pos = self.positions.get(code)
        if pos is None:
            raise ValueError(
                f"{code} 公司行为送转股除权时原持仓不存在；拒绝静默丢弃权益"
            )
        exact_new_shares = quantity * ratio
        if not isfinite(exact_new_shares) or exact_new_shares > 2**63 - 1:
            raise ValueError("送转股数量超出可处理范围")
        rounded_shares = round(exact_new_shares)
        if abs(exact_new_shares - rounded_shares) > 1e-8:
            raise ValueError("送转股产生零碎权益，必须先按公司行为规则处理现金补偿")
        new_shares = int(rounded_shares)
        if new_shares <= 0:
            return 0
        old_economic_quantity = pos.quantity + pos.pending_bonus_quantity
        new_economic_quantity = old_economic_quantity + new_shares
        if new_economic_quantity > 2**63 - 1:
            raise ValueError("送转股后经济持仓数量超过 int64 上限")
        new_average_cost = (
            pos.average_cost * old_economic_quantity / new_economic_quantity
        )
        new_last_price = (
            pos.last_price * old_economic_quantity / new_economic_quantity
            if pos.last_price > 0 else pos.last_price
        )
        new_market_value = new_economic_quantity * new_last_price
        new_quantity = pos.quantity + (new_shares if sellable else 0)
        new_pending = pos.pending_bonus_quantity + (0 if sellable else new_shares)
        new_sellable = pos.sellable_quantity + (new_shares if sellable else 0)
        if not all(isfinite(value) for value in (
            new_average_cost, new_last_price, new_market_value
        )):
            raise ValueError("送转股后持仓估值超出有限数值范围")
        pos.quantity = new_quantity
        pos.pending_bonus_quantity = new_pending
        pos.sellable_quantity = new_sellable
        pos.average_cost = new_average_cost
        pos.last_price = new_last_price
        pos.market_value = new_market_value
        return new_shares

    def credit_bonus_shares(self, code: str, quantity: int, trade_date):
        """Move ex-date economic entitlements into the tradable share balance."""
        code = _require_action_code(code)
        quantity = _require_action_quantity(quantity, "送转股到账数量")
        _require_action_date(trade_date, "送转股到账日期")
        if quantity == 0:
            return 0
        pos = self.positions.get(code)
        if pos is None or pos.pending_bonus_quantity < quantity:
            raise ValueError(f"{code} 待到账送转股数量不足，拒绝重复或越权到账")
        new_pending = pos.pending_bonus_quantity - quantity
        new_quantity = pos.quantity + quantity
        new_sellable = pos.sellable_quantity + quantity
        if new_quantity > 2**63 - 1 or new_sellable > 2**63 - 1:
            raise ValueError("送转股到账后持仓数量超过 int64 上限")
        new_market_value = (new_quantity + new_pending) * pos.last_price
        if not isfinite(new_market_value):
            raise ValueError("送转股到账后持仓市值超出有限数值范围")
        pos.pending_bonus_quantity = new_pending
        pos.quantity = new_quantity
        pos.sellable_quantity = new_sellable
        pos.market_value = new_market_value
        return quantity

    def apply_rights_subscription(self, code: str, eligible_quantity: int, rights_ratio: float,
                                   rights_price: float, trade_date):
        """Pay for record-date rights; credited shares are added on the credit date."""
        code = _require_action_code(code)
        eligible_quantity = _require_action_quantity(eligible_quantity, "配股权益数量")
        ratio = _require_action_number(rights_ratio, "配股比例", minimum=0)
        price = _require_action_number(rights_price, "配股价格", minimum=0)
        _require_action_date(trade_date, "配股缴款日期")
        exact_quantity = eligible_quantity * ratio
        if exact_quantity == 0:
            return {"quantity": 0, "cash_paid": 0.0}
        if not isfinite(exact_quantity) or exact_quantity > 2**63 - 1:
            raise ValueError("配股数量超出可处理范围")
        rounded_quantity = round(exact_quantity)
        if abs(exact_quantity - rounded_quantity) > 1e-8:
            raise ValueError("配股产生零碎权益，必须先按公司行为规则处理现金补偿")
        quantity = int(rounded_quantity)
        if quantity <= 0:
            return {"quantity": 0, "cash_paid": 0.0}
        cash_paid = quantity * price
        if not isfinite(cash_paid):
            raise ValueError("配股缴款金额超出有限数值范围")
        if cash_paid > self.cash + 1e-8:
            raise ValueError(f"{code} 配股缴款资金不足：需要 {cash_paid:.2f}，可用现金 {self.cash:.2f}")
        new_cash = self.cash - cash_paid
        if not isfinite(new_cash):
            raise ValueError("配股缴款后现金超出有限数值范围")
        self.cash = new_cash
        return {"quantity": quantity, "cash_paid": cash_paid, "unit_cost": float(rights_price)}

    def apply_rights_credit(self, code: str, quantity: int, unit_cost: float, trade_date):
        code = _require_action_code(code)
        quantity = _require_action_quantity(quantity, "配股到账数量")
        unit_cost = _require_action_number(unit_cost, "配股单位成本", minimum=0)
        _require_action_date(trade_date, "配股到账日期")
        if quantity == 0:
            return 0
        pos = self.positions.get(code)
        old_quantity = (
            _require_action_quantity(pos.quantity, "配股到账前持仓数量")
            if pos is not None else 0
        )
        old_pending_quantity = (
            _require_action_quantity(
                pos.pending_bonus_quantity, "配股到账前待到账股份数量"
            )
            if pos is not None else 0
        )
        old_sellable_quantity = (
            _require_action_quantity(pos.sellable_quantity, "配股到账前可卖持仓数量")
            if pos is not None else 0
        )
        if old_sellable_quantity > old_quantity:
            raise ValueError("配股到账前可卖数量超过实际持仓数量")
        old_economic_quantity = old_quantity + old_pending_quantity
        old_cost = (
            _require_action_number(pos.average_cost, "配股到账前平均成本", minimum=0)
            if pos is not None else 0.0
        )
        old_price = (
            _require_action_number(pos.last_price, "配股到账前最新价格", minimum=0)
            if pos is not None else 0.0
        )
        new_quantity = old_quantity + quantity
        new_sellable_quantity = old_sellable_quantity + quantity
        new_economic_quantity = old_economic_quantity + quantity
        if (
            new_economic_quantity > 2**63 - 1
            or new_quantity > 2**63 - 1
            or new_sellable_quantity > new_quantity
            or new_sellable_quantity > 2**63 - 1
        ):
            raise ValueError("配股到账后持仓/可卖数量超过 int64 上限或关系无效")
        total_cost = old_cost * old_economic_quantity + unit_cost * quantity
        new_average_cost = total_cost / new_economic_quantity
        new_last_price = old_price if old_price > 0 else unit_cost
        new_market_value = new_economic_quantity * new_last_price
        if not all(isfinite(value) for value in (
            total_cost, new_average_cost, new_market_value
        )):
            raise ValueError("配股到账后持仓成本/估值超出有限数值范围")
        if pos is None:
            pos = Position(code=code)
            self.positions[code] = pos
        pos.average_cost = new_average_cost
        pos.quantity = new_quantity
        pos.sellable_quantity = new_sellable_quantity
        if old_price <= 0:
            pos.last_price = new_last_price
            pos.last_price_date = trade_date
            pos.valuation_status = "corporate_action_estimate"
        pos.market_value = new_market_value
        return int(quantity)

    def apply_share_ratio_adjustment(self, code: str, ratio: float, trade_date):
        """Apply an integral split/consolidation while preserving every share entitlement."""
        from math import isfinite
        from numbers import Real

        if not isinstance(code, str) or not code.strip():
            raise ValueError("证券代码必须是非空字符串")
        code = code.strip()
        if type(trade_date) is not date:
            raise ValueError("拆并股生效日期必须是纯 date")
        if isinstance(ratio, bool) or not isinstance(ratio, Real):
            raise ValueError("拆并股比例必须是有限正数")
        ratio = float(ratio)
        if not isfinite(ratio) or ratio <= 0:
            raise ValueError("拆并股比例必须是有限正数")
        pos = self.positions.get(code)
        if pos is None or ratio == 1:
            return {"old_quantity": 0, "new_quantity": 0, "fractional_shares": 0.0}

        old_qty = _require_action_quantity(
            pos.quantity, "拆并股前持仓数量"
        )
        old_pending = _require_action_quantity(
            pos.pending_bonus_quantity, "拆并股前待到账股份数量"
        )
        old_sellable = _require_action_quantity(
            pos.sellable_quantity, "拆并股前可卖持仓数量"
        )
        if old_sellable > old_qty:
            raise ValueError(f"{code} 拆并股前可卖数量超过实际持仓数量")
        old_economic_quantity = old_qty + old_pending
        if old_economic_quantity > 2**63 - 1:
            raise ValueError(f"{code} 拆并股前经济持仓数量超过 int64 上限")
        old_average_cost = _require_action_number(
            pos.average_cost, "拆并股前平均成本", minimum=0
        )
        old_last_price = _require_action_number(
            pos.last_price, "拆并股前最新价格", minimum=0
        )
        exact_economic_quantity = old_economic_quantity * ratio
        if not isfinite(exact_economic_quantity):
            raise ValueError(f"{code} 拆并股后持仓数量超出有限数值范围")
        if exact_economic_quantity > 2**63 - 1:
            raise ValueError(f"{code} 拆并股后持仓数量超过 int64 上限")
        new_economic_quantity = round(exact_economic_quantity)
        fractional = exact_economic_quantity - new_economic_quantity
        if abs(fractional) > 1e-8:
            raise ValueError(
                f"{code} 拆并股产生 {fractional:.8f} 股零碎权益；"
                "必须先提供明确的零碎股现金补偿规则，拒绝静默丢失权益"
            )

        exact_pending = old_pending * ratio
        if not isfinite(exact_pending):
            raise ValueError(f"{code} 拆并股后待到账数量超出有限数值范围")
        new_pending = round(exact_pending)
        if abs(exact_pending - new_pending) > 1e-8:
            raise ValueError(
                f"{code} 待到账送转股换算产生零碎权益；"
                "必须先提供明确的零碎股处理规则"
            )
        new_qty = new_economic_quantity - new_pending
        exact_sellable = old_sellable * ratio
        if not isfinite(exact_sellable):
            raise ValueError(f"{code} 拆并股后可卖数量超出有限数值范围")
        new_sellable = round(exact_sellable)
        if abs(exact_sellable - new_sellable) > 1e-8:
            raise ValueError(
                f"{code} 可卖持仓换算产生零碎股份；拒绝在未明确 T+1 归属时舍入"
            )

        old_total_cost = old_average_cost * old_economic_quantity
        new_average_cost = (
            old_total_cost / new_economic_quantity if new_economic_quantity else 0.0
        )
        new_last_price = old_last_price / ratio if old_last_price > 0 else old_last_price
        new_market_value = new_economic_quantity * new_last_price
        if (
            new_sellable < 0 or new_sellable > new_qty
            or new_sellable > 2**63 - 1
        ):
            raise ValueError(f"{code} 拆并股后的可卖数量超出 int64/实际持仓范围")
        if not all(isfinite(value) for value in (
            exact_economic_quantity, old_total_cost, new_average_cost,
            new_last_price, new_market_value,
        )):
            raise ValueError(f"{code} 拆并股后成本/价格/市值超出有限数值范围")

        # All calculations and fractional-entitlement checks finish before mutation.
        pos.quantity = new_qty
        pos.pending_bonus_quantity = new_pending
        pos.sellable_quantity = new_sellable
        pos.average_cost = new_average_cost
        pos.last_price = new_last_price
        pos.market_value = new_market_value
        if new_economic_quantity == 0:
            self.positions.pop(code, None)
        return {
            "old_quantity": old_qty, "new_quantity": new_qty,
            "old_pending_bonus_quantity": old_pending,
            "new_pending_bonus_quantity": new_pending,
            "fractional_shares": 0.0,
        }

    def apply_delisting_cash_settlement(self, code: str, cash_per_share: float, trade_date):
        code = _require_action_code(code)
        price = _require_action_number(cash_per_share, "退市结算价", minimum=0)
        _require_action_date(trade_date, "退市结算日期")
        pos = self.positions.get(code)
        if pos is None:
            return None
        physical_quantity = _require_action_quantity(
            pos.quantity, "退市结算持仓数量"
        )
        pending_quantity = _require_action_quantity(
            pos.pending_bonus_quantity, "退市结算待到账股份数量"
        )
        sellable_quantity = _require_action_quantity(
            pos.sellable_quantity, "退市结算可卖持仓数量"
        )
        if (
            physical_quantity + pending_quantity > 2**63 - 1
            or sellable_quantity > physical_quantity
        ):
            raise ValueError("退市结算持仓数量/可卖数量关系无效")
        quantity = physical_quantity + pending_quantity
        average_cost = _require_action_number(
            pos.average_cost, "退市结算持仓平均成本", minimum=0
        )
        current_cash = _require_action_number(
            self.cash, "退市结算前组合现金", minimum=0
        )
        if pos.buy_date is not None and type(pos.buy_date) is not date:
            raise ValueError("退市结算持仓买入日期无效")
        proceeds = quantity * price
        cost_basis = quantity * average_cost
        new_cash = current_cash + proceeds
        pnl = proceeds - cost_basis
        realized_return = proceeds / cost_basis - 1 if cost_basis else None
        if (
            not all(isfinite(value) for value in (
                proceeds, cost_basis, new_cash, pnl,
            ))
            or (realized_return is not None and not isfinite(realized_return))
        ):
            raise ValueError("退市结算金额/成本/损益/结算后现金超出有限数值范围")
        record = {
            "code": code,
            "buy_date": pos.buy_date.isoformat() if pos.buy_date else None,
            "sell_date": trade_date.isoformat(),
            "quantity": quantity,
            "cost_basis": cost_basis,
            "net_proceeds": proceeds,
            "pnl": pnl,
            "return": realized_return,
            "exit_type": "delisting_cash_settlement",
        }
        self.cash = new_cash
        self.realized_trades.append(record)
        self.positions.pop(code, None)
        return {"quantity": quantity, "cash_proceeds": proceeds, "cost_basis": cost_basis}

    def apply_share_exchange(self, source_code: str, target_code: str, exchange_ratio: float,
                             fractional_cash_price: float, trade_date):
        """Convert a complete, settled source position into target shares.

        Pending bonus entitlements are deliberately rejected: their legal
        conversion terms cannot be inferred from a share-only exchange ratio.
        """
        from math import isfinite
        from numbers import Real

        if not isinstance(source_code, str) or not source_code.strip():
            raise ValueError("source_code 必须是非空字符串")
        if not isinstance(target_code, str) or not target_code.strip():
            raise ValueError("target_code 必须是非空字符串")
        source_code, target_code = source_code.strip(), target_code.strip()
        if source_code == target_code:
            raise ValueError("证券变更的 source_code 与 target_code 不能相同")
        if type(trade_date) is not date:
            raise ValueError("换股生效日期必须是纯 date")
        if isinstance(exchange_ratio, bool) or not isinstance(exchange_ratio, Real):
            raise ValueError("换股比例必须是有限正数")
        if isinstance(fractional_cash_price, bool) or not isinstance(fractional_cash_price, Real):
            raise ValueError("零碎股现金价格必须是有限非负数")
        exchange_ratio = float(exchange_ratio)
        fractional_cash_price = float(fractional_cash_price)
        if not isfinite(exchange_ratio) or exchange_ratio <= 0:
            raise ValueError("换股比例必须是有限正数")
        if not isfinite(fractional_cash_price) or fractional_cash_price < 0:
            raise ValueError("零碎股现金价格必须是有限非负数")

        source = self.positions.get(source_code)
        if source is None:
            return {
                "source_quantity": 0, "target_quantity": 0,
                "fractional_shares": 0.0, "fractional_cash": 0.0,
            }
        source_pending = _require_action_quantity(
            source.pending_bonus_quantity, "换股源证券待到账股份数量"
        )
        if source_pending:
            raise ValueError(
                f"{source_code} 存在尚未到账的送转股权益，拒绝在权益未结清时换股"
            )
        old_qty = _require_action_quantity(
            source.quantity, "换股源证券持仓数量", allow_zero=False
        )
        source_sellable = _require_action_quantity(
            source.sellable_quantity, "换股源证券可卖持仓数量"
        )
        if source_sellable > old_qty:
            raise ValueError("换股源证券可卖数量超过实际持仓数量")
        source_average_cost = _require_action_number(
            source.average_cost, "换股源证券平均成本", minimum=0
        )
        source_last_price = _require_action_number(
            source.last_price, "换股源证券最新价格", minimum=0
        )
        if source.buy_date is not None and type(source.buy_date) is not date:
            raise ValueError("换股源证券买入日期无效")
        exact_target_qty = old_qty * exchange_ratio
        if not isfinite(exact_target_qty) or exact_target_qty > 2**63 - 1:
            raise ValueError("换股后目标持仓数量超过 int64 上限")
        target_qty = int(exact_target_qty)
        fractional = exact_target_qty - target_qty
        total_cost = source_average_cost * old_qty
        fractional_cash = fractional * fractional_cash_price
        fractional_cost = (
            total_cost * (fractional / exact_target_qty)
            if exact_target_qty > 0 else 0.0
        )
        transferred_cost = max(0.0, total_cost - fractional_cost)

        # Calculate and validate the complete post-action state before mutation.
        if not all(isfinite(value) for value in (
            total_cost, fractional_cash, fractional_cost, transferred_cost,
        )):
            raise ValueError("换股成本/零碎股现金超出有限数值范围")

        existing_target = self.positions.get(target_code)
        target_physical_quantity = (
            _require_action_quantity(
                existing_target.quantity, "换股目标证券持仓数量"
            )
            if existing_target is not None else 0
        )
        target_pending_quantity = (
            _require_action_quantity(
                existing_target.pending_bonus_quantity, "换股目标证券待到账股份数量"
            )
            if existing_target is not None else 0
        )
        existing_sellable = (
            _require_action_quantity(
                existing_target.sellable_quantity, "换股目标证券可卖持仓数量"
            )
            if existing_target is not None else 0
        )
        if existing_sellable > target_physical_quantity:
            raise ValueError("换股目标证券可卖数量超过实际持仓数量")
        target_average_cost_existing = (
            _require_action_number(
                existing_target.average_cost, "换股目标证券平均成本", minimum=0
            )
            if existing_target is not None else 0.0
        )
        target_economic_quantity = target_physical_quantity + target_pending_quantity
        if target_economic_quantity > 2**63 - 1:
            raise ValueError("换股前目标证券经济持仓数量超过 int64 上限")
        target_total_quantity = target_economic_quantity + target_qty
        if target_total_quantity > 2**63 - 1:
            raise ValueError("换股后目标证券经济持仓数量超过 int64 上限")
        target_had_position = target_economic_quantity > 0
        exact_converted_sellable = source_sellable * exchange_ratio
        if not isfinite(exact_converted_sellable):
            raise ValueError("换股后可卖持仓数量超出有限数值范围")
        converted_sellable = min(target_qty, int(exact_converted_sellable))
        target_sellable = (
            (existing_sellable)
            + converted_sellable
        )
        if target_sellable > (target_physical_quantity + target_qty):
            raise ValueError("换股后目标证券可卖数量超过经济持仓数量")

        target_last_price = (
            _require_action_number(
                existing_target.last_price, "换股目标证券最新价格", minimum=0
            )
            if existing_target is not None else 0.0
        )
        target_stale_sessions = (
            _require_action_quantity(
                existing_target.stale_sessions, "换股目标证券 stale_sessions"
            )
            if existing_target is not None else 0
        )
        if existing_target is not None and existing_target.valuation_status not in (
            "fresh", "stale", "suspended", "delisted", "unknown",
            "corporate_action_estimate",
        ):
            raise ValueError("换股目标证券估值状态无效")
        target_last_price_date = (
            existing_target.last_price_date if existing_target is not None else None
        )
        target_valuation_status = (
            existing_target.valuation_status if existing_target is not None else "fresh"
        )
        if not target_had_position and source_last_price > 0:
            target_last_price = source_last_price / exchange_ratio
            target_last_price_date = source.last_price_date
            target_stale_sessions = source.stale_sessions
            target_valuation_status = "corporate_action_estimate"
        target_market_value = target_total_quantity * target_last_price
        combined_cost = (
            target_average_cost_existing * target_economic_quantity
        ) + transferred_cost
        target_average_cost = (
            combined_cost / target_total_quantity if target_total_quantity else 0.0
        )
        current_cash = _require_action_number(self.cash, "换股前组合现金", minimum=0)
        new_cash = current_cash + fractional_cash
        fractional_pnl = fractional_cash - fractional_cost
        fractional_return = (
            fractional_cash / fractional_cost - 1.0
            if fractional_cost else None
        )
        if not all(isfinite(value) for value in (
            target_last_price, target_market_value, combined_cost,
            target_average_cost, new_cash, fractional_pnl,
        )) or (
            fractional_return is not None and not isfinite(fractional_return)
        ):
            raise ValueError("换股后现金/成本/估值/零碎股损益超出有限数值范围")

        if fractional > 1e-10:
            self.realized_trades.append({
                "code": source_code, "target_code": target_code,
                "buy_date": source.buy_date.isoformat() if source.buy_date else None,
                "sell_date": trade_date.isoformat(), "quantity": fractional,
                "cost_basis": fractional_cost, "net_proceeds": fractional_cash,
                "pnl": fractional_pnl, "return": fractional_return,
                "exit_type": "share_exchange_fractional_cash",
            })

        self.cash = new_cash
        self.positions.pop(source_code, None)
        if target_qty > 0:
            target = existing_target or Position(code=target_code)
            target.average_cost = target_average_cost
            target.quantity += target_qty
            target.sellable_quantity = target_sellable
            target.last_price = target_last_price
            target.last_price_date = target_last_price_date
            target.stale_sessions = target_stale_sessions
            target.valuation_status = target_valuation_status
            if target.buy_date is None or (
                source.buy_date is not None and source.buy_date < target.buy_date
            ):
                target.buy_date = source.buy_date
            target.market_value = target_market_value
            self.positions[target_code] = target

        target_position = self.positions.get(target_code)
        target_sellable_quantity = (
            int(target_position.sellable_quantity) if target_position is not None else 0
        )
        return {
            "source_quantity": old_qty, "target_quantity": target_qty,
            "target_sellable_quantity": target_sellable_quantity,
            "fractional_shares": fractional, "fractional_cash": fractional_cash,
            "transferred_cost_basis": transferred_cost,
        }

