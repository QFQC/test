from dataclasses import asdict
from datetime import date, datetime
from .models import Position, Fill


class Portfolio:
    def __init__(self, initial_cash: float):
        self.initial_cash = float(initial_cash)
        self.cash = float(initial_cash)
        self.positions: dict[str, Position] = {}
        self.realized_trades: list[dict] = []
        self.dividend_receivables: dict[str, dict] = {}

    def apply_buy(self, fill: Fill):
        pos = self.positions.setdefault(fill.code, Position(code=fill.code))
        was_flat = pos.quantity == 0
        total_cost = fill.gross_amount + fill.commission + fill.transfer_fee
        old_economic_quantity = pos.quantity + pos.pending_bonus_quantity
        new_economic_quantity = old_economic_quantity + fill.quantity
        pos.average_cost = (
            (pos.average_cost * old_economic_quantity + total_cost) / new_economic_quantity
            if new_economic_quantity else 0.0
        )
        pos.quantity += fill.quantity
        if was_flat or pos.buy_date is None:
            pos.buy_date = fill.trade_date
        pos.last_price = fill.price
        pos.last_price_date = fill.trade_date
        pos.stale_sessions = 0
        pos.valuation_status = "fresh"
        self.cash += fill.net_cash_change

    def apply_sell(self, fill: Fill):
        pos = self.positions.get(fill.code)
        if pos is None or fill.quantity > pos.sellable_quantity:
            raise ValueError("卖出数量超过可卖持仓")
        cost_basis = pos.average_cost * fill.quantity
        net_proceeds = fill.gross_amount - fill.commission - fill.stamp_duty - fill.transfer_fee
        self.realized_trades.append({
            "code": fill.code,
            "buy_date": pos.buy_date.isoformat() if pos.buy_date else None,
            "sell_date": fill.trade_date.isoformat(),
            "quantity": fill.quantity,
            "cost_basis": cost_basis,
            "net_proceeds": net_proceeds,
            "pnl": net_proceeds - cost_basis,
            "return": (net_proceeds / cost_basis - 1) if cost_basis else None,
            "exit_type": "market_sell",
        })
        pos.quantity -= fill.quantity
        pos.sellable_quantity -= fill.quantity
        self.cash += fill.net_cash_change
        if pos.quantity == 0 and pos.pending_bonus_quantity == 0:
            self.positions.pop(fill.code, None)
        else:
            pos.market_value = (pos.quantity + pos.pending_bonus_quantity) * pos.last_price

    def roll_trade_day(self):
        for pos in self.positions.values():
            pos.sellable_quantity = pos.quantity

    def mark_to_market(self, prices: dict[str, float], trade_date=None, statuses=None):
        statuses = statuses or {}
        market_value = 0.0
        for code, pos in self.positions.items():
            price = prices.get(code)
            status = statuses.get(code)
            if price is not None and price > 0:
                pos.last_price = float(price)
                pos.last_price_date = trade_date
                pos.stale_sessions = 0
                pos.valuation_status = "delisted" if status == "delisted" else "fresh"
            else:
                pos.stale_sessions += 1
                if status in ("suspended", "delisted", "unknown"):
                    pos.valuation_status = status
                else:
                    pos.valuation_status = "stale"
            pos.market_value = (pos.quantity + pos.pending_bonus_quantity) * pos.last_price
            market_value += pos.market_value
        receivables = self.total_dividend_receivables
        return {
            "cash": self.cash,
            "dividend_receivables": receivables,
            "market_value": market_value,
            "equity": self.cash + receivables + market_value,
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
                    or qty <= 0 or sellable < 0 or sellable > qty or pending_bonus < 0
                    or isinstance(stale_sessions, bool) or not isinstance(stale_sessions, int)
                    or stale_sessions < 0
                    or not isinstance(valuation_status, str) or not valuation_status.strip()):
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
            restored[code] = Position(
                code=code, quantity=qty, sellable_quantity=sellable,
                average_cost=cost, last_price=last, market_value=market_value,
                pending_bonus_quantity=pending_bonus,
                buy_date=buy_date, last_price_date=price_date,
                stale_sessions=stale_sessions,
                valuation_status=valuation_status,
            )
        if any(not isinstance(row, dict) for row in realized):
            raise ValueError("Portfolio 已实现交易记录格式无效")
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
        self.realized_trades = [dict(row) for row in realized]
        self.dividend_receivables = receivables

    def accrue_cash_dividend(
        self, event_id: str, code: str, eligible_quantity: int,
        cash_per_share: float, tax_rate: float, pay_date,
    ) -> float:
        """Recognize a record-date dividend right as a non-cash asset."""
        key = str(event_id).strip()
        security_code = str(code).strip()
        gross_rate, tax = float(cash_per_share), float(tax_rate)
        if not key or key in self.dividend_receivables:
            raise ValueError("现金分红应收事件编号不能为空且不得重复")
        if not security_code or not isinstance(pay_date, date) or isinstance(pay_date, datetime):
            raise ValueError("现金分红应收证券代码/派息日期必须有效且为纯日期")
        if (
            isinstance(eligible_quantity, bool) or not isinstance(eligible_quantity, int)
            or eligible_quantity < 0 or not isfinite(gross_rate) or gross_rate < 0
            or not isfinite(tax) or not 0 <= tax <= 1
        ):
            raise ValueError("现金分红应收数量/金额/税率无效")
        amount = eligible_quantity * gross_rate * (1.0 - tax)
        if not isfinite(amount) or amount < 0:
            raise ValueError("现金分红应收金额无效")
        self.dividend_receivables[key] = {
            "code": security_code, "amount": amount,
            "pay_date": pay_date.isoformat(),
        }
        return amount

    def settle_cash_dividend(self, event_id: str, trade_date) -> float:
        """Convert a recognized dividend receivable into cash on its pay date."""
        if not isinstance(trade_date, date) or isinstance(trade_date, datetime):
            raise ValueError("现金分红结算日期必须为纯日期")
        key = str(event_id).strip()
        item = self.dividend_receivables.get(key)
        if item is None:
            raise ValueError(f"找不到现金分红应收记录：{key}")
        if trade_date.isoformat() < item["pay_date"]:
            raise ValueError(f"现金分红尚未到派息日：{key}")
        amount = float(item["amount"])
        self.cash += amount
        self.dividend_receivables.pop(key)
        return amount

    @property
    def total_dividend_receivables(self) -> float:
        return sum(float(row["amount"]) for row in self.dividend_receivables.values())

    def apply_cash_dividend(self, code: str, eligible_quantity: int, cash_per_share: float):
        if eligible_quantity <= 0 or cash_per_share <= 0:
            return 0.0
        amount = float(eligible_quantity) * float(cash_per_share)
        self.cash += amount
        return amount

    def apply_bonus_shares(self, code: str, eligible_quantity: int, share_ratio: float,
                           trade_date, *, sellable: bool = True):
        """Apply the economic share entitlement; pending shares stay non-sellable until credit."""
        if eligible_quantity <= 0 or share_ratio <= 0:
            return 0
        pos = self.positions.get(code)
        if pos is None:
            raise ValueError(
                f"{code} 公司行为送转股除权时原持仓不存在；拒绝静默丢弃权益"
            )
        new_shares = int(eligible_quantity * float(share_ratio))
        if new_shares <= 0:
            return 0
        old_economic_quantity = pos.quantity + pos.pending_bonus_quantity
        new_economic_quantity = old_economic_quantity + new_shares
        pos.average_cost = pos.average_cost * old_economic_quantity / new_economic_quantity
        if sellable:
            pos.quantity += new_shares
            pos.sellable_quantity += new_shares
        else:
            pos.pending_bonus_quantity += new_shares
        if pos.last_price > 0:
            pos.last_price = pos.last_price * old_economic_quantity / new_economic_quantity
        pos.market_value = new_economic_quantity * pos.last_price
        return new_shares

    def credit_bonus_shares(self, code: str, quantity: int, trade_date):
        """Move ex-date economic entitlements into the tradable share balance."""
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0:
            raise ValueError("送转股到账数量必须是非负整数")
        if quantity == 0:
            return 0
        pos = self.positions.get(code)
        if pos is None or pos.pending_bonus_quantity < quantity:
            raise ValueError(f"{code} 待到账送转股数量不足，拒绝重复或越权到账")
        pos.pending_bonus_quantity -= quantity
        pos.quantity += quantity
        pos.sellable_quantity += quantity
        pos.market_value = (pos.quantity + pos.pending_bonus_quantity) * pos.last_price
        return quantity

    def apply_rights_subscription(self, code: str, eligible_quantity: int, rights_ratio: float,
                                   rights_price: float, trade_date):
        """Pay for record-date rights; credited shares are added on the credit date."""
        if eligible_quantity <= 0 or rights_ratio <= 0:
            return {"quantity": 0, "cash_paid": 0.0}
        quantity = int(eligible_quantity * float(rights_ratio))
        if quantity <= 0:
            return {"quantity": 0, "cash_paid": 0.0}
        cash_paid = quantity * float(rights_price)
        if cash_paid > self.cash + 1e-8:
            raise ValueError(f"{code} 配股缴款资金不足：需要 {cash_paid:.2f}，可用现金 {self.cash:.2f}")
        self.cash -= cash_paid
        return {"quantity": quantity, "cash_paid": cash_paid, "unit_cost": float(rights_price)}

    def apply_rights_credit(self, code: str, quantity: int, unit_cost: float, trade_date):
        if quantity <= 0:
            return 0
        pos = self.positions.setdefault(code, Position(code=code))
        old_economic_quantity = pos.quantity + pos.pending_bonus_quantity
        new_economic_quantity = old_economic_quantity + int(quantity)
        total_cost = pos.average_cost * old_economic_quantity + float(unit_cost) * int(quantity)
        pos.average_cost = total_cost / new_economic_quantity if new_economic_quantity else 0.0
        pos.quantity += int(quantity)
        pos.sellable_quantity += int(quantity)
        if pos.last_price <= 0:
            pos.last_price = float(unit_cost)
            pos.last_price_date = trade_date
            pos.valuation_status = "corporate_action_estimate"
        pos.market_value = (pos.quantity + pos.pending_bonus_quantity) * pos.last_price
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

        old_qty = pos.quantity
        old_pending = pos.pending_bonus_quantity
        old_economic_quantity = old_qty + old_pending
        exact_economic_quantity = old_economic_quantity * ratio
        new_economic_quantity = round(exact_economic_quantity)
        fractional = exact_economic_quantity - new_economic_quantity
        if abs(fractional) > 1e-8:
            raise ValueError(
                f"{code} 拆并股产生 {fractional:.8f} 股零碎权益；"
                "必须先提供明确的零碎股现金补偿规则，拒绝静默丢失权益"
            )

        exact_pending = old_pending * ratio
        new_pending = round(exact_pending)
        if abs(exact_pending - new_pending) > 1e-8:
            raise ValueError(
                f"{code} 待到账送转股换算产生零碎权益；"
                "必须先提供明确的零碎股处理规则"
            )
        new_qty = new_economic_quantity - new_pending
        exact_sellable = pos.sellable_quantity * ratio
        new_sellable = round(exact_sellable)
        if abs(exact_sellable - new_sellable) > 1e-8:
            raise ValueError(
                f"{code} 可卖持仓换算产生零碎股份；拒绝在未明确 T+1 归属时舍入"
            )

        old_total_cost = pos.average_cost * old_economic_quantity
        new_average_cost = (
            old_total_cost / new_economic_quantity if new_economic_quantity else 0.0
        )
        new_last_price = pos.last_price / ratio if pos.last_price > 0 else pos.last_price
        new_market_value = new_economic_quantity * new_last_price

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
        pos = self.positions.get(code)
        if pos is None:
            return None
        price = float(cash_per_share)
        if price < 0 or not price < float("inf"):
            raise ValueError("退市结算价必须是有限非负数")
        quantity = pos.quantity + pos.pending_bonus_quantity
        proceeds = quantity * price
        cost_basis = quantity * pos.average_cost
        self.cash += proceeds
        self.realized_trades.append({
            "code": code,
            "buy_date": pos.buy_date.isoformat() if pos.buy_date else None,
            "sell_date": trade_date.isoformat(),
            "quantity": quantity,
            "cost_basis": cost_basis,
            "net_proceeds": proceeds,
            "pnl": proceeds - cost_basis,
            "return": (proceeds / cost_basis - 1) if cost_basis else None,
            "exit_type": "delisting_cash_settlement",
        })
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
        if source.pending_bonus_quantity:
            raise ValueError(
                f"{source_code} 存在尚未到账的送转股权益，拒绝在权益未结清时换股"
            )

        old_qty = int(source.quantity)
        exact_target_qty = old_qty * exchange_ratio
        target_qty = int(exact_target_qty)
        fractional = exact_target_qty - target_qty
        total_cost = float(source.average_cost) * old_qty
        fractional_cash = fractional * fractional_cash_price
        fractional_cost = (
            total_cost * fractional / exact_target_qty
            if exact_target_qty > 0 else 0.0
        )
        transferred_cost = max(0.0, total_cost - fractional_cost)

        # Validate the target-side state before mutating cash or either position.
        existing_target = self.positions.get(target_code)
        target_economic_quantity = (
            existing_target.quantity + existing_target.pending_bonus_quantity
            if existing_target is not None else 0
        )
        target_total_quantity = target_economic_quantity + target_qty
        target_had_position = target_economic_quantity > 0
        source_sellable = int(source.sellable_quantity)
        converted_sellable = min(target_qty, int(source_sellable * exchange_ratio))

        if fractional > 1e-10:
            self.cash += fractional_cash
            self.realized_trades.append({
                "code": source_code, "target_code": target_code,
                "buy_date": source.buy_date.isoformat() if source.buy_date else None,
                "sell_date": trade_date.isoformat(), "quantity": fractional,
                "cost_basis": fractional_cost, "net_proceeds": fractional_cash,
                "pnl": fractional_cash - fractional_cost,
                "return": (fractional_cash / fractional_cost - 1) if fractional_cost else None,
                "exit_type": "share_exchange_fractional_cash",
            })

        self.positions.pop(source_code, None)
        if target_qty > 0:
            target = existing_target or Position(code=target_code)
            combined_cost = target.average_cost * target_economic_quantity + transferred_cost
            target.average_cost = (
                combined_cost / target_total_quantity if target_total_quantity else 0.0
            )
            target.quantity += target_qty
            target.sellable_quantity += converted_sellable
            if target.buy_date is None or (
                source.buy_date is not None and source.buy_date < target.buy_date
            ):
                target.buy_date = source.buy_date
            if not target_had_position and source.last_price > 0:
                target.last_price = source.last_price / exchange_ratio
                target.last_price_date = source.last_price_date
                target.stale_sessions = source.stale_sessions
                target.valuation_status = "corporate_action_estimate"
            target.market_value = (
                target.quantity + target.pending_bonus_quantity
            ) * target.last_price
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

