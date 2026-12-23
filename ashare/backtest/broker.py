from datetime import date
from numbers import Integral
from math import isfinite

from .commission import (
    FeeSchedule, fee_schedule_to_dict, resolve_historical_fee_schedule,
)
from .models import Fill, Order


class SimulatedBroker:
    """Conservative daily-bar execution simulator.

    Daily volume is treated as share volume. Orders are capped by a configurable
    participation rate; this is a liquidity approximation, not order-book replay.
    """

    def __init__(self, config, portfolio, stock_metadata, historical_fee_schedules=None):
        self.config = config
        self.portfolio = portfolio
        self.stock_metadata = stock_metadata
        self.historical_fee_schedules = historical_fee_schedules
        self.fees = FeeSchedule(
            config.commission_rate, config.min_commission,
            config.stamp_duty_rate, config.transfer_fee_rate,
        )
        self.fills = []
        self.orders = []
        self._next_order_id = 1

    def submit_market_order(self, code, side, signal_date, execute_date,
                            quantity, reason=""):
        if not isinstance(code, str) or not code.strip():
            raise ValueError("订单证券代码必须是非空字符串")
        if side not in ("buy", "sell"):
            raise ValueError("订单方向必须是 buy 或 sell")
        if type(signal_date) is not date or type(execute_date) is not date:
            raise ValueError("订单信号日期和执行日期必须是纯 date")
        if not isinstance(reason, str):
            raise ValueError("订单原因必须是字符串")
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, Integral)
            or quantity <= 0
            or quantity > 2**63 - 1
        ):
            raise ValueError("订单数量必须是正整数且不超过 int64 上限")
        if execute_date <= signal_date:
            raise ValueError("订单执行日期必须晚于信号日期")
        order = Order(
            self._next_order_id, code.strip(), side, signal_date,
            execute_date, int(quantity), reason,
        )
        self._next_order_id += 1
        self.orders.append(order)
        return order

    def export_state(self) -> dict:
        """Export orders, fills, and the monotonic order-id counter."""
        from dataclasses import asdict
        def encode_record(obj):
            row = asdict(obj)
            for key, value in list(row.items()):
                if hasattr(value, "isoformat"):
                    row[key] = value.isoformat()
            # V17 strategy attribution is attached dynamically to Order instances.
            if hasattr(obj, "strategy_allocations"):
                row["strategy_allocations"] = dict(obj.strategy_allocations)
            if hasattr(obj, "strategy_sell_names"):
                row["strategy_sell_names"] = list(obj.strategy_sell_names)
            return row
        return {
            "schema_version": 1,
            "next_order_id": int(self._next_order_id),
            "orders": [encode_record(order) for order in self.orders],
            "fills": [encode_record(fill) for fill in self.fills],
        }

    def restore_state(self, state: dict) -> None:
        """Restore broker lifecycle state without replacing its config/account refs."""
        from datetime import date
        from math import isfinite
        if not isinstance(state, dict) or state.get("schema_version") != 1:
            raise ValueError("Broker 快照版本无效或不受支持")

        def snapshot_number(name, value, *, minimum=None):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Broker 快照数值字段无效：{name}")
            normalized = float(value)
            if not isfinite(normalized) or (minimum is not None and normalized < minimum):
                raise ValueError(f"Broker 快照数值字段无效：{name}")
            return normalized
        order_rows, fill_rows = state.get("orders"), state.get("fills")
        next_id = state.get("next_order_id")
        if (not isinstance(order_rows, list) or not isinstance(fill_rows, list)
                or isinstance(next_id, bool) or not isinstance(next_id, int) or next_id <= 0):
            raise ValueError("Broker 快照结构无效")
        orders, ids = [], set()
        for row in order_rows:
            if not isinstance(row, dict):
                raise ValueError("Broker 订单记录格式无效")
            oid = row.get("order_id"); qty = row.get("quantity"); filled = row.get("filled_quantity", 0)
            if (isinstance(oid, bool) or not isinstance(oid, int) or oid <= 0 or oid in ids
                    or isinstance(qty, bool) or not isinstance(qty, int) or not 0 < qty <= 2**63 - 1
                    or isinstance(filled, bool) or not isinstance(filled, int)
                    or not 0 <= filled <= qty or filled > 2**63 - 1):
                raise ValueError("Broker 快照订单编号/数量无效")
            if row.get("side") not in ("buy", "sell") or row.get("status") not in ("pending", "partially_filled", "filled", "cancelled", "rejected", "expired"):
                raise ValueError("Broker 快照订单方向/状态无效")
            ids.add(oid)
            raw_code = row.get("code")
            if not isinstance(raw_code, str):
                raise ValueError("Broker 快照订单证券代码必须是字符串")
            code = raw_code.strip()
            attempts = row.get("attempt_count", 0)
            if (not code or isinstance(attempts, bool) or not isinstance(attempts, int)
                    or attempts < 0):
                raise ValueError("Broker 快照订单代码/撮合次数无效")
            raw_signal_date = row.get("signal_date")
            raw_execute_date = row.get("execute_date")
            if not isinstance(raw_signal_date, str) or not isinstance(raw_execute_date, str):
                raise ValueError("Broker 快照订单信号日期/执行日期必须是 ISO 日期字符串")
            try:
                signal_date = date.fromisoformat(raw_signal_date)
                execute_date = date.fromisoformat(raw_execute_date)
            except ValueError as exc:
                raise ValueError("Broker 快照订单信号日期/执行日期无效或非标准 ISO 日期") from exc
            if (
                signal_date.isoformat() != raw_signal_date
                or execute_date.isoformat() != raw_execute_date
            ):
                raise ValueError("Broker 快照订单信号日期/执行日期必须是标准 ISO 日期")
            if execute_date <= signal_date:
                raise ValueError("Broker 快照订单执行日期必须晚于信号日期")
            raw_attribution = row.get("attribution", {})
            if (not isinstance(raw_attribution, dict)
                    or any(not isinstance(key, str) for key in raw_attribution)):
                raise ValueError("Broker 快照订单归因格式无效")
            reason = row.get("reason", "")
            if not isinstance(reason, str):
                raise ValueError("Broker 快照订单原因必须是字符串")
            reject_reason = row.get("reject_reason")
            if reject_reason is not None and not isinstance(reject_reason, str):
                raise ValueError("Broker 快照订单拒绝原因必须是字符串")
            raw_fee_schedule = row.get("fee_schedule")
            raw_fee_source = row.get("fee_schedule_source")
            if raw_fee_schedule is not None:
                required_fee_fields = {
                    "commission_rate", "min_commission",
                    "stamp_duty_rate", "transfer_fee_rate",
                }
                if (
                    not isinstance(raw_fee_schedule, dict)
                    or set(raw_fee_schedule) != required_fee_fields
                    or not isinstance(raw_fee_source, str)
                    or not raw_fee_source.strip()
                ):
                    raise ValueError("Broker 快照订单历史费率格式/来源无效")
                try:
                    restored_fee_schedule = fee_schedule_to_dict(FeeSchedule(
                        **{
                            name: snapshot_number(name, raw_fee_schedule[name], minimum=0)
                            for name in required_fee_fields
                        }
                    ))
                except (TypeError, ValueError, KeyError) as exc:
                    raise ValueError("Broker 快照订单历史费率数值字段无效") from exc
                restored_fee_source = raw_fee_source.strip()
            else:
                if raw_fee_source is not None:
                    raise ValueError("Broker 快照订单费率来源缺少对应费率")
                restored_fee_schedule = None
                restored_fee_source = None
            order = Order(
                order_id=oid, code=code, side=row["side"],
                signal_date=signal_date,
                execute_date=execute_date, quantity=qty,
                reason=reason, status=row.get("status", "pending"),
                reject_reason=reject_reason, filled_quantity=filled,
                attempt_count=attempts,
                gross_filled_amount=snapshot_number("gross_filled_amount", row.get("gross_filled_amount", 0.0), minimum=0),
                commission_paid=snapshot_number("commission_paid", row.get("commission_paid", 0.0), minimum=0),
                stamp_duty_paid=snapshot_number("stamp_duty_paid", row.get("stamp_duty_paid", 0.0), minimum=0),
                transfer_fee_paid=snapshot_number("transfer_fee_paid", row.get("transfer_fee_paid", 0.0), minimum=0),
                fee_schedule=restored_fee_schedule,
                fee_schedule_source=restored_fee_source,
                attribution=dict(raw_attribution),
            )
            for field in ("gross_filled_amount", "commission_paid", "stamp_duty_paid", "transfer_fee_paid"):
                value = getattr(order, field)
                if not isfinite(value) or value < -1e-8:
                    raise ValueError(f"Broker 快照订单费用/金额无效：{field}")
            if (
                (order.status == "rejected" and filled != 0)
                or (order.status == "filled" and filled != qty)
                or (order.status == "partially_filled" and not 0 < filled < qty)
                or (order.status == "pending" and filled != 0)
                or (filled == qty and order.status != "filled")
                or (0 < filled < qty and order.status in ("pending", "filled"))
            ):
                raise ValueError("Broker 快照订单状态与累计成交数量不一致")
            if "strategy_allocations" in row:
                allocations = row["strategy_allocations"]
                if not isinstance(allocations, dict) or not allocations:
                    raise ValueError("Broker 快照策略资金归属格式无效")
                normalized = {}
                for name, weight in allocations.items():
                    value = snapshot_number("strategy_allocation", weight, minimum=0)
                    if not isinstance(name, str) or not name.strip():
                        raise ValueError("Broker 快照策略资金归属包含无效值")
                    normalized_name = name.strip()
                    if normalized_name in normalized:
                        raise ValueError("Broker 快照策略资金归属名称规范化后重复")
                    if value <= 0:
                        raise ValueError("Broker 快照策略资金归属权重必须为正数")
                    normalized[normalized_name] = value
                if abs(sum(normalized.values()) - 1.0) > 1e-6:
                    raise ValueError("Broker 快照策略资金归属权重之和必须为 1")
                order.strategy_allocations = normalized
            if "strategy_sell_names" in row:
                names = row["strategy_sell_names"]
                if not isinstance(names, list) or any(not isinstance(x, str) or not x.strip() for x in names) or len(names) != len(set(names)):
                    raise ValueError("Broker 快照策略卖出归属格式无效")
                normalized_names = [name.strip() for name in names]
                if len(normalized_names) != len(set(normalized_names)):
                    raise ValueError("Broker 快照策略卖出归属名称规范化后重复")
                order.strategy_sell_names = normalized_names
            orders.append(order)
        fills = []
        fill_totals = {}
        for row in fill_rows:
            if not isinstance(row, dict):
                raise ValueError("Broker 快照成交记录格式无效")
            fill_order_id = row.get("order_id")
            if (
                isinstance(fill_order_id, bool) or not isinstance(fill_order_id, int)
                or fill_order_id not in ids
            ):
                raise ValueError("Broker 快照成交记录缺少有效对应订单")
            quantity = row.get("quantity")
            if (
                isinstance(quantity, bool)
                or not isinstance(quantity, int)
                or quantity <= 0
                or quantity > 2**63 - 1
            ):
                raise ValueError("Broker 快照成交数量必须是正整数且不超过 int64 上限")
            fill_code = row.get("code")
            if not isinstance(fill_code, str) or not fill_code.strip():
                raise ValueError("Broker 快照成交证券代码无效")
            if row.get("side") not in ("buy", "sell"):
                raise ValueError("Broker 快照成交方向无效")
            raw_trade_date = row.get("trade_date")
            if not isinstance(raw_trade_date, str):
                raise ValueError("Broker 快照成交日期必须是 ISO 日期字符串")
            try:
                trade_date = date.fromisoformat(raw_trade_date)
            except ValueError as exc:
                raise ValueError("Broker 快照成交日期无效") from exc
            if trade_date.isoformat() != raw_trade_date:
                raise ValueError("Broker 快照成交日期必须是标准 ISO 日期")
            raw_attribution = row.get("attribution", {})
            if (not isinstance(raw_attribution, dict)
                    or any(not isinstance(key, str) for key in raw_attribution)):
                raise ValueError("Broker 快照成交归因格式无效")
            fill = Fill(
                order_id=fill_order_id, code=fill_code.strip(), side=row["side"],
                trade_date=trade_date, quantity=quantity,
                price=snapshot_number("fill.price", row["price"], minimum=0), gross_amount=snapshot_number("fill.gross_amount", row["gross_amount"], minimum=0),
                commission=snapshot_number("fill.commission", row["commission"], minimum=0), stamp_duty=snapshot_number("fill.stamp_duty", row["stamp_duty"], minimum=0),
                transfer_fee=snapshot_number("fill.transfer_fee", row["transfer_fee"], minimum=0), slippage=snapshot_number("fill.slippage", row["slippage"], minimum=0),
                net_cash_change=snapshot_number("fill.net_cash_change", row["net_cash_change"]),
                attribution=dict(raw_attribution),
            )
            numeric = (fill.price, fill.gross_amount, fill.commission, fill.stamp_duty,
                       fill.transfer_fee, fill.slippage, fill.net_cash_change)
            if (fill.side not in ("buy", "sell") or not fill.code.strip()
                    or any(not isfinite(x) for x in numeric)
                    or fill.price <= 0 or fill.gross_amount <= 0
                    or min(fill.commission, fill.stamp_duty, fill.transfer_fee, fill.slippage) < -1e-8):
                raise ValueError("Broker 快照成交价格/费用/方向无效")
            expected_gross = fill.price * fill.quantity
            if abs(fill.gross_amount - expected_gross) > max(0.02, expected_gross * 1e-9):
                raise ValueError("Broker 快照成交金额与成交价格/数量不一致")
            fees_total = fill.commission + fill.stamp_duty + fill.transfer_fee
            expected_cash_change = (
                -(fill.gross_amount + fees_total)
                if fill.side == "buy" else fill.gross_amount - fees_total
            )
            if abs(fill.net_cash_change - expected_cash_change) > 0.02:
                raise ValueError("Broker 快照成交净现金变动与成交金额/费用不一致")
            fills.append(fill)
            total = fill_totals.setdefault(
                fill.order_id,
                {
                    "quantity": 0, "gross": 0.0, "commission": 0.0,
                    "stamp": 0.0, "transfer": 0.0, "last_trade_date": None,
                },
            )
            if (
                total["last_trade_date"] is not None
                and fill.trade_date < total["last_trade_date"]
            ):
                raise ValueError(
                    f"Broker 快照订单 {fill.order_id} 成交日期顺序倒置"
                )
            total["last_trade_date"] = fill.trade_date
            total["quantity"] += fill.quantity
            if total["quantity"] > 2**63 - 1:
                raise ValueError(
                    f"Broker 快照订单 {fill.order_id} 累计成交数量超过 int64 上限"
                )
            total["gross"] += fill.gross_amount
            total["commission"] += fill.commission
            total["stamp"] += fill.stamp_duty
            total["transfer"] += fill.transfer_fee
            if not all(isfinite(total[key]) for key in (
                "gross", "commission", "stamp", "transfer"
            )):
                raise ValueError(
                    f"Broker 快照订单 {fill.order_id} 累计成交金额/费用溢出"
                )
        order_lookup = {order.order_id: order for order in orders}
        for order in orders:
            total = fill_totals.get(order.order_id, {"quantity": 0, "gross": 0.0, "commission": 0.0, "stamp": 0.0, "transfer": 0.0})
            if total["quantity"] != order.filled_quantity:
                raise ValueError(f"Broker 快照订单 {order.order_id} 状态与累计成交数量/成交明细不一致")
            if total["quantity"] > 0 and order.fee_schedule is None:
                raise ValueError(
                    f"Broker 快照订单 {order.order_id} 已有成交但缺少锁定的历史费率"
                )
            if abs(total["gross"] - order.gross_filled_amount) > 0.02:
                raise ValueError(f"Broker 快照订单 {order.order_id} 累计成交金额与成交明细不一致")
            for field, key in (("commission_paid", "commission"), ("stamp_duty_paid", "stamp"), ("transfer_fee_paid", "transfer")):
                if abs(getattr(order, field) - total[key]) > 0.02:
                    raise ValueError(f"Broker 快照订单 {order.order_id} 费用与成交明细不一致：{field}")
        for fill in fills:
            order = order_lookup[fill.order_id]
            if fill.code != order.code or fill.side != order.side or fill.trade_date < order.execute_date:
                raise ValueError(f"Broker 快照成交 {fill.order_id} 与订单证券/方向/日期不一致")
        if next_id <= max(ids, default=0):
            raise ValueError("Broker 快照 next_order_id 必须大于所有已有订单编号")
        self.orders, self.fills, self._next_order_id = orders, fills, next_id

    @staticmethod
    def _is_locked_limit(bar, side):
        upper, lower = bar.get("upper_limit"), bar.get("lower_limit")
        open_price = float(bar["open"])
        high, low = float(bar["high"]), float(bar["low"])
        if side == "buy" and upper is not None:
            return (
                abs(open_price - float(upper)) < 0.005
                and abs(high - float(upper)) < 0.005
                and abs(low - float(upper)) < 0.005
            )
        if side == "sell" and lower is not None:
            return (
                abs(open_price - float(lower)) < 0.005
                and abs(high - float(lower)) < 0.005
                and abs(low - float(lower)) < 0.005
            )
        return False

    def _defer_or_reject(self, order, reason):
        order.reject_reason = reason
        if order.filled_quantity:
            order.status = "partially_filled"
        else:
            order.status = "rejected"

    def _close_order(self, order_id, status, reason):
        """Move an active order to a terminal state without undoing prior fills."""
        from numbers import Integral

        if isinstance(order_id, bool) or not isinstance(order_id, Integral) or order_id <= 0:
            raise ValueError("订单编号必须是正整数")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("订单结束原因必须是非空字符串")
        order = next(
            (item for item in self.orders if item.order_id == int(order_id)),
            None,
        )
        if order is None:
            raise KeyError(f"订单不存在：{order_id}")
        if order.status not in ("pending", "partially_filled"):
            return False
        order.status = status
        order.reject_reason = reason.strip()
        return True

    def cancel_order(self, order_id, reason="用户撤单"):
        """Cancel the unfilled remainder; previously executed fills remain booked."""
        return self._close_order(order_id, "cancelled", reason)

    def expire_order(self, order_id, reason="订单过期"):
        """Expire the unfilled remainder; previously executed fills remain booked."""
        return self._close_order(order_id, "expired", reason)

    def execute_order(self, order, bar, trade_date):
        # Orders are owned by the broker that issued them. Accepting a detached
        # or foreign order can book a fill into this portfolio while mutating a
        # different broker's order state, making both snapshots unreconcilable.
        if not any(owned is order for owned in self.orders):
            raise ValueError("订单不属于当前模拟券商实例")
        if order.status not in ("pending", "partially_filled"):
            return None
        if type(trade_date) is not date:
            raise ValueError("成交日期必须是纯 date")
        if trade_date < order.execute_date:
            raise ValueError("订单不得在计划执行日期之前撮合")
        order.attempt_count += 1
        remaining = order.remaining_quantity
        if remaining <= 0:
            order.status = "filled"
            order.reject_reason = None
            return None
        if bar is not None and bar.get("security_status") == "suspended":
            self._defer_or_reject(order, "历史状态标记为停牌")
            return None
        if bar is not None and bar.get("security_status") == "delisted":
            self._defer_or_reject(order, "历史状态标记为退市，无法继续交易")
            return None
        if bar is not None and bar.get("security_status") == "unknown":
            self._defer_or_reject(order, "缺少当日历史证券状态，按保守规则拒绝成交")
            return None
        if bar is None:
            self._defer_or_reject(order, "当日无行情，可能停牌或缺失")
            return None
        security_status = bar.get("security_status")
        if security_status is not None and security_status not in {
            "active", "suspended", "delisted", "unknown",
        }:
            self._defer_or_reject(order, "当日历史证券状态值无效")
            return None
        if "_no_price_limit" in bar and not isinstance(bar["_no_price_limit"], bool):
            self._defer_or_reject(order, "_no_price_limit 必须是布尔值")
            return None

        try:
            volume = float(bar["volume"])
            open_price = float(bar["open"])
            high, low = float(bar["high"]), float(bar["low"])
        except (KeyError, TypeError, ValueError):
            self._defer_or_reject(order, "行情字段缺失或格式无效")
            return None
        if not all(isfinite(value) for value in (volume, open_price, high, low)):
            self._defer_or_reject(order, "行情包含 NaN 或无穷大数值")
            return None
        if volume <= 0:
            self._defer_or_reject(order, "成交量为零或负数")
            return None
        if min(open_price, high, low) <= 0 or high < low:
            self._defer_or_reject(order, "OHLC 价格必须为正数且最高价不低于最低价")
            return None
        if not (low <= open_price <= high):
            self._defer_or_reject(order, "开盘价不在当日价格区间")
            return None

        upper, lower = bar.get("upper_limit"), bar.get("lower_limit")
        for name, value in (("upper_limit", upper), ("lower_limit", lower)):
            if value is not None:
                try:
                    numeric_limit = float(value)
                except (TypeError, ValueError, OverflowError):
                    self._defer_or_reject(order, f"{name} 不是有效价格")
                    return None
                if not isfinite(numeric_limit) or numeric_limit <= 0:
                    self._defer_or_reject(order, f"{name} 必须是有限正数")
                    return None
        if upper is not None and lower is not None and float(lower) > float(upper):
            self._defer_or_reject(order, "涨跌停价区间无效")
            return None
        if (
            not bar.get("_no_price_limit", False)
            and upper is not None and lower is not None
            and (high > float(upper) + 0.005 or low < float(lower) - 0.005)
        ):
            self._defer_or_reject(order, "OHLC 行情超出当日涨跌停价格区间")
            return None
        if not bar.get("_no_price_limit", False):
            if upper is None or lower is None:
                if not self.config.allow_unverified_limit_fill:
                    self._defer_or_reject(order, "缺少可验证涨跌停价")
                    return None
            elif self._is_locked_limit(bar, order.side):
                self._defer_or_reject(
                    order,
                    "一字涨停，保守判定不可买入" if order.side == "buy"
                    else "一字跌停，保守判定不可卖出",
                )
                return None

        participation = float(self.config.max_participation_rate)
        volume_capacity = int(volume * participation)
        volume_capacity = volume_capacity // self.config.lot_size * self.config.lot_size
        if volume_capacity <= 0:
            self._defer_or_reject(order, "成交量参与率对应的可成交数量不足一手")
            return None

        if order.fee_schedule is not None:
            fee_schedule = FeeSchedule(**order.fee_schedule)
            fee_schedule_source = order.fee_schedule_source or "restored_order_state"
        elif self.historical_fee_schedules is not None:
            fee_schedule = resolve_historical_fee_schedule(
                trade_date, self.historical_fee_schedules
            )
            matching_rows = self.historical_fee_schedules[
                (self.historical_fee_schedules.effective_from.dt.date <= trade_date)
                & (self.historical_fee_schedules.effective_to.dt.date >= trade_date)
            ]
            fee_schedule_source = str(matching_rows.iloc[0]["source"])
        else:
            fee_schedule = self.fees
            fee_schedule_source = "backtest_config"

        slippage = float(self.config.slippage_rate)
        price = open_price * (1 + slippage if order.side == "buy" else 1 - slippage)
        # Daily OHLC cannot support fills outside the observed session range.
        price = min(price, high) if order.side == "buy" else max(price, low)
        # Slippage must not create a fill outside a verified daily price band.
        if not bar.get("_no_price_limit", False):
            if order.side == "buy" and upper is not None:
                price = min(price, float(upper))
            elif order.side == "sell" and lower is not None:
                price = max(price, float(lower))
        quantity = min(remaining, volume_capacity)

        if order.side == "buy":
            max_lots = quantity // self.config.lot_size
            low_lots, high_lots = 0, max_lots
            while low_lots < high_lots:
                mid_lots = (low_lots + high_lots + 1) // 2
                candidate_amount = price * mid_lots * self.config.lot_size
                cumulative_fee = fee_schedule.calculate(
                    "buy", order.gross_filled_amount + candidate_amount
                )
                incremental_fee = (
                    cumulative_fee["commission"] - order.commission_paid
                    + cumulative_fee["transfer_fee"] - order.transfer_fee_paid
                )
                candidate_total_cost = candidate_amount + incremental_fee
                fits_strategy_cash = True
                strategy_cash_available = getattr(
                    order, "_strategy_cash_available", None
                )
                if strategy_cash_available is not None:
                    allocations = getattr(order, "strategy_allocations", None)
                    if not isinstance(strategy_cash_available, dict) or not isinstance(allocations, dict) or not allocations:
                        fits_strategy_cash = False
                    else:
                        try:
                            weights = {
                                name: float(weight)
                                for name, weight in allocations.items()
                            }
                            weight_total = sum(weights.values())
                            if (
                                any(not isinstance(name, str) or not name.strip() for name in weights)
                                or any(not isfinite(weight) or weight <= 0 for weight in weights.values())
                                or not isfinite(weight_total) or weight_total <= 0
                            ):
                                raise ValueError("invalid strategy weights")
                            normalized = {
                                name: weight / weight_total
                                for name, weight in weights.items()
                            }
                            candidate_quantity = mid_lots * self.config.lot_size
                            raw_allocations = {
                                name: candidate_quantity * weight
                                for name, weight in normalized.items()
                            }
                            assigned = {
                                name: int(raw_quantity)
                                for name, raw_quantity in raw_allocations.items()
                            }
                            remainder = candidate_quantity - sum(assigned.values())
                            remainder_order = sorted(
                                normalized,
                                key=lambda name: (
                                    raw_allocations[name] - assigned[name],
                                    normalized[name],
                                    name,
                                ),
                                reverse=True,
                            )
                            for name in remainder_order[:remainder]:
                                assigned[name] += 1
                            allocated_cost = 0.0
                            allocated_names = [
                                name for name, shares in assigned.items() if shares
                            ]
                            for index, strategy_name in enumerate(allocated_names):
                                available = float(
                                    strategy_cash_available.get(strategy_name, 0.0)
                                )
                                part_cost = (
                                    candidate_total_cost - allocated_cost
                                    if index == len(allocated_names) - 1
                                    else candidate_total_cost
                                    * assigned[strategy_name] / candidate_quantity
                                )
                                allocated_cost += part_cost
                                if (
                                    not isfinite(available) or available < 0
                                    or part_cost > available + 1e-8
                                ):
                                    fits_strategy_cash = False
                                    break
                        except (TypeError, ValueError, OverflowError):
                            fits_strategy_cash = False
                if (
                    candidate_total_cost <= self.portfolio.cash + 1e-8
                    and fits_strategy_cash
                ):
                    low_lots = mid_lots
                else:
                    high_lots = mid_lots - 1
            quantity = low_lots * self.config.lot_size
        else:
            pos = self.portfolio.positions.get(order.code)
            sellable = pos.sellable_quantity if pos else 0
            quantity = min(quantity, sellable)
            if (
                pos is not None
                and remaining == pos.quantity
                and sellable == pos.quantity
                and quantity == remaining
            ):
                pass
            else:
                quantity = quantity // self.config.lot_size * self.config.lot_size

        if quantity <= 0:
            self._defer_or_reject(order, "可用资金、成交量或可卖数量不足")
            return None

        amount = price * quantity
        cumulative_amount = order.gross_filled_amount + amount
        cumulative_fee = fee_schedule.calculate(order.side, cumulative_amount)
        fee = {
            "commission": cumulative_fee["commission"] - order.commission_paid,
            "stamp_duty": cumulative_fee["stamp_duty"] - order.stamp_duty_paid,
            "transfer_fee": cumulative_fee["transfer_fee"] - order.transfer_fee_paid,
        }
        fee["total"] = fee["commission"] + fee["stamp_duty"] + fee["transfer_fee"]
        net = -(amount + fee["total"]) if order.side == "buy" else amount - fee["total"]
        if order.side == "buy" and -net > self.portfolio.cash + 1e-8:
            self._defer_or_reject(order, "扣费后现金不足")
            return None
        if order.side == "sell" and net < -1e-8:
            self._defer_or_reject(
                order, "卖出成交金额不足以覆盖佣金、印花税和过户费"
            )
            return None

        fill = Fill(
            order.order_id, order.code, order.side, trade_date, quantity,
            price, amount, fee["commission"], fee["stamp_duty"],
            fee["transfer_fee"], abs(price - open_price) * quantity, net,
            attribution=dict(order.attribution or {}),
        )
        # Persist the fee schedule only after the portfolio has accepted
        # the fill. A rejected booking must not freeze a historical schedule
        # before the order's first successful execution.
        if order.side == "buy":
            self.portfolio.apply_buy(fill)
        else:
            self.portfolio.apply_sell(fill)

        if order.fee_schedule is None:
            order.fee_schedule = fee_schedule_to_dict(fee_schedule)
        if not order.fee_schedule_source:
            order.fee_schedule_source = fee_schedule_source

        order.filled_quantity += quantity
        order.gross_filled_amount = cumulative_amount
        order.commission_paid += fee["commission"]
        order.stamp_duty_paid += fee["stamp_duty"]
        order.transfer_fee_paid += fee["transfer_fee"]
        order.reject_reason = (
            None if order.remaining_quantity == 0
            else f"成交量/资金限制，剩余 {order.remaining_quantity} 股"
        )
        order.status = "filled" if order.remaining_quantity == 0 else "partially_filled"
        self.fills.append(fill)
        return fill
