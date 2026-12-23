from datetime import timedelta
from math import isfinite
from copy import copy, deepcopy
from dataclasses import asdict
from pathlib import Path
import os
import tempfile
import pandas as pd
from io import BytesIO
import hashlib

from ashare.strategies.strategy_context import StrategyContext
from ashare.strategies.strategy_service import run_strategy
from ashare.backtest.data_loader import (
    load_backtest_data, load_stock_metadata, load_calendar,
)
from ashare.backtest.models import BacktestResult, BacktestError
from ashare.backtest.checkpoint import (
    export_backtest_checkpoint, restore_backtest_checkpoint,
    fingerprint_payload, build_engine_checkpoint, validate_engine_checkpoint,
    BacktestCheckpointStore,
)
from ashare.backtest.portfolio import Portfolio
from ashare.backtest.broker import SimulatedBroker
from ashare.backtest.risk import target_quantities
from ashare.backtest.portfolio_analytics import (
    load_industry_map, industry_on_day, estimate_annualized_volatility,
    build_daily_risk_snapshot, summarize_portfolio_risk, build_trade_attribution,
)
from ashare.backtest.risk_manager import RiskManager, RiskPolicy
from ashare.backtest.performance import calculate_performance
from ashare.backtest.benchmark import compare_benchmark
from ashare.backtest.commission import load_historical_fee_schedules
from ashare.backtest.market_events import (
    load_security_status, load_corporate_actions, load_delisting_settlements,
    validate_corporate_action_coverage, resolve_cash_ex_date,
    resolve_share_ex_date, status_on_day,
)
from ashare.backtest.historical_rules import (
    load_historical_price_limits, load_historical_limit_rules,
    resolve_historical_price_limit,
)
from ashare.backtest.security_reorganizations import load_security_reorganizations
from ashare.backtest.event_calendar import validate_event_calendar_dates
from ashare.backtest.multi_strategy import (
    MultiStrategyConfig, StrategySleeveLedger, resolve_signal_conflicts,
    allocate_capped_lots, build_strategy_attribution,
    build_strategy_equity_summary, _normalized_positive_weights,
)



def _signal_order_attribution(signal, *, strategy_names, strategy_version_ref=None):
    metadata = signal.metadata if isinstance(signal.metadata, dict) else {}
    safe_metadata = {
        key: metadata[key] for key in ("rule_fingerprint", "rule_segment")
        if isinstance(metadata.get(key), (str, int, float, bool))
    }
    names = sorted({str(name).strip() for name in strategy_names if isinstance(name, str) and name.strip()})
    payload = {
        "strategy_names": names,
        "strategy_version_ref": strategy_version_ref if isinstance(strategy_version_ref, dict) else None,
        "code": signal.code, "signal_date": signal.signal_date.isoformat(),
        "execute_date": signal.execute_date.isoformat() if signal.execute_date else None,
        "action": signal.action, "reason": signal.reason, "metadata": safe_metadata,
    }
    return {
        "signal_id": fingerprint_payload(payload),
        "strategy_names": names,
        "strategy_version_ref": payload["strategy_version_ref"],
        "signal_date": payload["signal_date"], "execute_date": payload["execute_date"],
        "action": signal.action, "signal_reason": signal.reason,
        "rule_fingerprint": safe_metadata.get("rule_fingerprint"),
        "rule_segment": safe_metadata.get("rule_segment"),
    }



_PIT_RULE_FIELDS = {"roe", "revenue_growth", "profit_growth", "debt_ratio"}


def _rule_tree_uses_pit_fundamentals(node) -> bool:
    if isinstance(node, dict):
        if node.get("field") in _PIT_RULE_FIELDS:
            return True
        return any(_rule_tree_uses_pit_fundamentals(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(_rule_tree_uses_pit_fundamentals(value) for value in node)
    return False


def _config_requires_pit_fundamentals(config, multi_strategy_config) -> bool:
    if config.strategy_name == "ml_stock_pool":
        return True
    if config.strategy_name == "rule_composer":
        return _rule_tree_uses_pit_fundamentals((config.strategy_params or {}).get("rules", {}))
    if multi_strategy_config is not None:
        for spec in multi_strategy_config.strategies:
            if spec.name == "ml_stock_pool":
                return True
            if spec.name == "rule_composer" and _rule_tree_uses_pit_fundamentals(
                (spec.params or {}).get("rules", {})
            ):
                return True
    return False


_EXTERNAL_CSV_FIELDS = (
    "factor_data_path", "security_status_path", "corporate_actions_path",
    "delisting_settlements_path", "security_reorganizations_path",
    "historical_price_limits_path", "historical_limit_rules_path",
    "industry_data_path", "historical_fee_schedule_path",
)


def _persist_external_input_artifact(artifact_root, raw: bytes, digest: str) -> str:
    """Persist bytes under a content-addressed name; never overwrite a mismatch."""
    root = Path(artifact_root).expanduser().resolve()
    target_dir = root / "external_inputs"
    target_dir.mkdir(parents=True, exist_ok=True)
    target_dir = target_dir.resolve()
    if not target_dir.is_relative_to(root):
        raise BacktestError("回测输入工件目录越界")
    target = target_dir / f"{digest}.csv"
    if target.is_symlink():
        raise BacktestError("回测输入工件不能是符号链接")
    if target.exists():
        existing = target.read_bytes()
        if hashlib.sha256(existing).hexdigest() != digest or len(existing) != len(raw):
            raise BacktestError("同一 SHA-256 地址下存在不一致的回测输入工件")
    else:
        fd, temporary = tempfile.mkstemp(prefix=".input-", suffix=".tmp", dir=str(target_dir))
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            # Atomic create semantics: an existing content-addressed artifact is
            # verified on the next read; replacement cannot change its digest.
            try:
                os.link(temporary, target)
            except FileExistsError:
                existing = target.read_bytes()
                if hashlib.sha256(existing).hexdigest() != digest or len(existing) != len(raw):
                    raise BacktestError("并发写入的回测输入工件校验失败")
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    return f"external_inputs/{digest}.csv"


def _capture_external_csv_inputs(config, artifact_root=None):
    """Read each external CSV once and optionally retain its exact bytes for replay."""
    snapshots = {}
    manifest = {}
    for field_name in _EXTERNAL_CSV_FIELDS:
        configured_path = getattr(config, field_name, None)
        if not configured_path:
            continue
        source = Path(configured_path).expanduser()
        if not source.is_file():
            raise BacktestError(f"找不到回测输入文件 {field_name}：{source}")
        try:
            raw = source.read_bytes()
        except OSError as exc:
            raise BacktestError(f"读取回测输入文件 {field_name} 失败：{exc}") from exc
        digest = hashlib.sha256(raw).hexdigest()
        item = {"sha256": digest, "size_bytes": len(raw)}
        if artifact_root is not None:
            item["artifact_ref"] = _persist_external_input_artifact(
                artifact_root, raw, digest,
            )
        snapshots[field_name] = raw
        manifest[field_name] = item
    return snapshots, manifest


def _publish_staged_account_state(
    portfolio, sleeve_ledger, portfolio_action, sleeve_action=None,
    risk_manager=None, risk_action=None,
):
    """Stage physical, sleeve and risk state together; publish only on success."""
    staged_portfolio = deepcopy(portfolio)
    staged_ledger = deepcopy(sleeve_ledger) if sleeve_ledger is not None else None
    staged_risk = deepcopy(risk_manager) if risk_manager is not None else None
    outcome = portfolio_action(staged_portfolio)
    if staged_ledger is not None:
        if sleeve_action is None:
            raise BacktestError("多策略公司行为缺少对应的袖套账本更新")
        sleeve_action(staged_ledger, outcome, staged_portfolio)
    if staged_risk is not None:
        if risk_action is None:
            raise BacktestError("公司行为缺少对应的风控状态更新")
        risk_action(staged_risk, outcome, staged_portfolio)
    portfolio.__dict__.clear()
    portfolio.__dict__.update(staged_portfolio.__dict__)
    if staged_ledger is not None:
        sleeve_ledger.__dict__.clear()
        sleeve_ledger.__dict__.update(staged_ledger.__dict__)
    if staged_risk is not None:
        risk_manager.__dict__.clear()
        risk_manager.__dict__.update(staged_risk.__dict__)
    return outcome


def _execute_order_transactionally(
    broker, order, bar, trade_date, sleeve_ledger, pre_fill_cost_basis,
):
    """Stage broker, physical portfolio and strategy-sleeve fill mutations together."""
    staged_broker = copy(broker)
    staged_portfolio = copy(broker.portfolio)
    staged_portfolio.positions = deepcopy(broker.portfolio.positions)
    staged_portfolio.realized_trades = list(broker.portfolio.realized_trades)
    staged_portfolio.dividend_receivables = dict(broker.portfolio.dividend_receivables)
    staged_broker.portfolio = staged_portfolio
    order_index = next(
        (index for index, candidate in enumerate(broker.orders) if candidate is order),
        None,
    )
    if order_index is None:
        order_index = next(
            (index for index, candidate in enumerate(broker.orders)
             if candidate.order_id == order.order_id),
            None,
        )
    if order_index is None:
        raise BacktestError(f"Broker 订单 {order.order_id} 不在活动订单账本中")
    # The broker's order ledger is authoritative. If the caller supplied a
    # detached object with the same order_id, publish back to the canonical
    # order rather than leaving broker.orders stale after a successful fill.
    order = broker.orders[order_index]
    staged_order = deepcopy(order)
    staged_broker.orders = list(broker.orders)
    staged_broker.orders[order_index] = staged_order
    # Refresh virtual cash headroom for every execution attempt. Partial fills
    # consume sleeve cash, so a persisted order must never reuse stale limits.
    if (
        staged_order.side == "buy"
        and sleeve_ledger is not None
        and hasattr(sleeve_ledger, "cash_by_strategy")
    ):
        staged_order._strategy_cash_available = dict(
            sleeve_ledger.cash_by_strategy
        )
    # Existing fills are immutable accounting records; only the staged list is appended.
    staged_broker.fills = list(broker.fills)
    fill = staged_broker.execute_order(staged_order, bar, trade_date)
    staged_ledger = None
    if sleeve_ledger is not None:
        # Deep-copy the complete ledger object so custom/test ledger state is
        # isolated too; shallow copies can leak list/dict mutations on rollback.
        staged_ledger = deepcopy(sleeve_ledger)
    if fill is not None and staged_ledger is not None:
        if fill.side == "buy":
            allocations = getattr(staged_order, "strategy_allocations", None)
            if not allocations:
                raise BacktestError(
                    f"多策略买入订单 {staged_order.order_id} 缺少策略资金归属"
                )
            staged_ledger.register_buy_fill(
                fill.code, int(fill.quantity),
                float(fill.gross_amount + fill.commission + fill.transfer_fee),
                allocations, trade_date,
            )
        else:
            staged_ledger.register_sell_fill(
                fill.code, int(fill.quantity),
                float(fill.gross_amount - fill.commission - fill.stamp_duty - fill.transfer_fee),
                trade_date,
                strategy_names=getattr(staged_order, "strategy_sell_names", None),
                total_cost_basis=pre_fill_cost_basis,
            )
    # No original object is touched until all three staged operations succeed.
    portfolio = broker.portfolio
    portfolio.__dict__.clear()
    portfolio.__dict__.update(staged_portfolio.__dict__)
    order.__dict__.clear()
    order.__dict__.update(staged_order.__dict__)
    broker.fills = staged_broker.fills
    if staged_ledger is not None:
        sleeve_ledger.__dict__.clear()
        sleeve_ledger.__dict__.update(staged_ledger.__dict__)
    return fill


# Increment when execution/accounting semantics change incompatibly with saved run state.
ENGINE_SEMANTICS_VERSION = 23


def _filter_listing_lifecycle(frame, metadata):
    """Exclude bars outside each security's factual listing interval."""
    if frame.empty:
        return frame.copy()
    filtered = frame.copy()
    metadata = metadata or {}
    frame_codes = set(filtered["code"].astype(str).unique())
    missing_metadata = sorted(frame_codes - set(metadata))
    if missing_metadata:
        raise BacktestError(
            "证券主数据缺失，无法核验上市/退市生命周期："
            + ", ".join(missing_metadata[:20])
        )
    trade_days = pd.to_datetime(filtered["trade_date"], errors="coerce").dt.date
    if trade_days.isna().any():
        raise BacktestError("行情存在无效交易日期，无法核验证券上市生命周期")
    keep = pd.Series(True, index=filtered.index)
    for code, meta in metadata.items():
        mask = filtered["code"] == code
        if not mask.any():
            continue
        raw_listing_date = meta.get("listing_date")
        if (
            raw_listing_date is None
            or pd.isna(raw_listing_date)
            or (isinstance(raw_listing_date, str) and not raw_listing_date.strip())
        ):
            raise BacktestError(
                f"证券 {code} 缺少 listing_date，无法核验上市生命周期"
            )
        for field, comparison in (("listing_date", "lower"), ("delisting_date", "upper")):
            raw = meta.get(field)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                continue
            try:
                boundary = pd.to_datetime(raw, errors="raise").date()
            except (TypeError, ValueError, OverflowError) as exc:
                raise BacktestError(f"证券 {code} 的 {field} 无效，拒绝使用未核验生命周期行情") from exc
            if comparison == "lower":
                keep.loc[mask] &= trade_days.loc[mask] >= boundary
            else:
                keep.loc[mask] &= trade_days.loc[mask] <= boundary
    return filtered.loc[keep].copy()



def _assert_no_unresolved_delisted_positions(portfolio, metadata=None, end_date=None):
    """Do not publish a completed backtest with estimated, unsettled delisted holdings."""
    metadata = metadata or {}
    unresolved = []
    for position in portfolio.positions.values():
        code = str(position.code)
        is_delisted = position.valuation_status == "delisted"
        raw_delisting_date = metadata.get(code, {}).get("delisting_date")
        if raw_delisting_date is not None and not pd.isna(raw_delisting_date):
            if not (isinstance(raw_delisting_date, str) and not raw_delisting_date.strip()):
                try:
                    delisting_date = pd.to_datetime(raw_delisting_date, errors="raise").date()
                except (TypeError, ValueError, OverflowError) as exc:
                    raise BacktestError(
                        f"证券 {code} 的 delisting_date 无效，无法核验最终持仓结算状态"
                    ) from exc
                if end_date is not None and delisting_date <= end_date:
                    is_delisted = True
        if not is_delisted:
            continue
        quantity = int(position.quantity) + int(position.pending_bonus_quantity)
        if quantity <= 0:
            continue
        unresolved.append({
            "code": code,
            "quantity": quantity,
            "last_price_date": (
                position.last_price_date.isoformat()
                if position.last_price_date is not None else None
            ),
        })
    if unresolved:
        details = "; ".join(
            f"{item['code']} quantity={item['quantity']} "
            f"last_price_date={item['last_price_date']}"
            for item in unresolved
        )
        raise BacktestError(
            "回测结束仍有未完成合同现金结算的退市持仓，"
            "最后收盘价仅为暂估值，不能作为可实现资产计入最终净值："
            f"{details}。请补充覆盖结算日的退市现金结算记录，"
            "或调整回测结束日期至结算完成之后。"
        )


def _infer_board(code, metadata):
    board = str(metadata.get("board") or "").strip()
    if board:
        return board
    code = str(code).lower()
    if code.startswith("bj") or code.startswith(("4", "8", "9")):
        return "北交所"
    if code.startswith(("sh688", "688")):
        return "科创板"
    if code.startswith(("sz300", "sz301", "300", "301")):
        return "创业板"
    if code.startswith(("sh", "sz", "60", "00", "001", "002", "003")):
        return "主板"
    return None


def _decorate_execution_bars(execution_data, metadata, calendar=None, status_data=None,
                            price_limit_data=None, limit_rule_data=None):
    """
    Attach limits using exact historical CSV first, then effective-dated rules.
    IPO-session counting uses each security's available historical bars, not
    the requested backtest calendar (which starts too late for older listings).
    """
    frame = execution_data.sort_values(["code", "trade_date"]).copy()
    prior_close = {}
    sessions_by_code = {}
    for code, group in frame.groupby("code"):
        group = group.sort_values("trade_date")
        dates = [ts.date() for ts in group["trade_date"].drop_duplicates()]
        sessions_by_code[code] = dates
        previous = group["close"].shift(1)
        for (_, row), prev in zip(group.iterrows(), previous):
            day = row["trade_date"].date()
            prior_close[(code, day)] = float(prev) if pd.notna(prev) else None

    price_limit_lookup = None
    if price_limit_data is not None:
        price_limit_lookup = {
            (str(item.code), item.trade_date.date()): (
                float(item.upper_limit), float(item.lower_limit)
            )
            for item in price_limit_data.itertuples(index=False)
        }

    decorated = {}
    for day, group in frame.groupby(frame.trade_date.dt.date):
        rows = {}
        for _, row in group.iterrows():
            code = row["code"]
            meta = metadata.get(code, {})
            listing_date = meta.get("listing_date")
            listing_sessions = None
            if listing_date:
                try:
                    listing_date = pd.to_datetime(listing_date).date()
                    listing_sessions = sum(
                        1 for d in sessions_by_code.get(code, [])
                        if listing_date <= d <= day
                    )
                except (TypeError, ValueError):
                    listing_sessions = None

            explicit_up = row.get("upper_limit")
            explicit_down = row.get("lower_limit")
            if pd.isna(explicit_up):
                explicit_up = None
            if pd.isna(explicit_down):
                explicit_down = None
            historical_status = status_on_day(status_data, code, day)
            is_st = (
                historical_status.get("is_st")
                if historical_status is not None else None
            )
            if is_st is None or pd.isna(is_st):
                is_st = row.get("is_st")
            if is_st is not None and pd.isna(is_st):
                is_st = None
            limits = resolve_historical_price_limit(
                code=code,
                trade_date=day,
                previous_close=prior_close.get((code, day)),
                board=_infer_board(code, meta),
                is_st=is_st,
                listing_trading_days=listing_sessions,
                db_upper=explicit_up,
                db_lower=explicit_down,
                price_limit_data=price_limit_lookup,
                limit_rule_data=limit_rule_data,
            )
            item = row.to_dict()
            item["upper_limit"] = limits.upper
            item["lower_limit"] = limits.lower
            item["_limit_verified"] = limits.verified
            item["_no_price_limit"] = (
                limits.verified and limits.upper is None and limits.lower is None
            )
            item["_limit_reason"] = limits.reason
            if historical_status is not None:
                security_status = historical_status["status"]
            elif status_data is not None:
                security_status = "unknown"
            else:
                tradestatus = row.get("tradestatus")
                if pd.isna(tradestatus):
                    security_status = "unknown"
                elif float(tradestatus) == 0:
                    security_status = "suspended"
                elif float(tradestatus) == 1:
                    security_status = "active"
                else:
                    security_status = "unknown"
            item["security_status"] = security_status
            rows[code] = item
        decorated[day] = rows
    return decorated


def _holding_session_counts(positions, calendar, trade_date):
    counts = {}
    for code, pos in positions.items():
        if pos.buy_date is None:
            counts[code] = 0
        else:
            counts[code] = sum(
                1 for day in calendar if pos.buy_date < day <= trade_date
            )
    return counts


def _resize_pending_sell_orders_after_bonus(pending, code, position, sleeve_ledger=None):
    """Expand deferred liquidation orders to include newly tradable bonus shares."""
    updated = 0
    for order in pending:
        if order.code != code or order.side != "sell" or order.remaining_quantity <= 0:
            continue
        strategy_names = getattr(order, "strategy_sell_names", None)
        if sleeve_ledger is not None and strategy_names:
            sellable = sleeve_ledger.sellable_quantity(code, strategy_names)
        else:
            sellable = position.sellable_quantity
        order.quantity = int(order.filled_quantity) + int(sellable)
        updated += 1
    return updated


def _unresolved_bonus_before_share_ratio_change(
    corporate_actions, action_entitlements, code, trade_date,
):
    """Find uncredited bonus shares whose quantity basis crosses a split date."""
    unresolved = []
    for action_idx, action in corporate_actions.iterrows():
        entitlement = action_entitlements.get(int(action_idx))
        credit_date = (
            action.share_credit_date.date()
            if pd.notna(action.share_credit_date) else None
        )
        if (
            str(action.code) == code
            and entitlement is not None
            and float(action.share_ratio) > 0
            and not entitlement.get("shares_credited", False)
            and credit_date is not None
            and trade_date <= credit_date
        ):
            unresolved.append(str(action.event_id))
    return unresolved


def _unresolved_rights_before_share_ratio_change(corporate_actions, action_entitlements, code, trade_date):
    """Find uncredited rights whose share quantity basis crosses a split date."""
    unresolved = []
    for action_idx, action in corporate_actions.iterrows():
        entitlement = action_entitlements.get(int(action_idx))
        credit_date = action.rights_credit_date.date() if pd.notna(action.rights_credit_date) else None
        if (str(action.code) == code and entitlement is not None
                and float(action.rights_ratio) > 0 and bool(action.rights_subscribe)
                and not entitlement.get("rights_credited", False)
                and credit_date is not None and trade_date <= credit_date):
            unresolved.append(str(action.event_id))
    return unresolved


def _cancel_pending_orders_for_share_ratio_change(pending, code):
    """Cancel unfilled orders whose share quantities predate a split/consolidation."""
    retained = []
    cancelled = 0
    for order in pending:
        if order.code == code and order.remaining_quantity > 0:
            order.status = "cancelled"
            order.reject_reason = "证券发生拆并股，未成交订单因股份数量口径变化而取消"
            cancelled += 1
        else:
            retained.append(order)
    pending[:] = retained
    return cancelled


def _assert_multi_strategy_reconciliation(portfolio, sleeve_ledger, trade_date):
    """Fail closed if virtual sleeve holdings diverge from the physical account."""
    sleeve_by_code = {}
    for row in sleeve_ledger.snapshot():
        item = sleeve_by_code.setdefault(
            row["code"], {"quantity": 0, "sellable_quantity": 0, "cost_basis": 0.0}
        )
        item["quantity"] += int(row["quantity"])
        item["sellable_quantity"] += int(row["sellable_quantity"])
        item["cost_basis"] += float(row["cost_basis"])

    all_codes = set(portfolio.positions) | set(sleeve_by_code)
    for code in sorted(all_codes):
        physical = portfolio.positions.get(code)
        sleeve = sleeve_by_code.get(
            code, {"quantity": 0, "sellable_quantity": 0, "cost_basis": 0.0}
        )
        physical_quantity = (
            int(physical.quantity + physical.pending_bonus_quantity)
            if physical is not None else 0
        )
        physical_sellable = int(physical.sellable_quantity) if physical is not None else 0
        physical_cost = (
            float(physical.average_cost) * physical_quantity if physical is not None else 0.0
        )
        if sleeve["quantity"] != physical_quantity:
            raise BacktestError(
                f"{trade_date} {code} 策略虚拟持仓数量与组合持仓不平："
                f"{sleeve['quantity']} != {physical_quantity}"
            )
        if sleeve["sellable_quantity"] != physical_sellable:
            raise BacktestError(
                f"{trade_date} {code} 策略虚拟可卖数量与组合可卖数量不平："
                f"{sleeve['sellable_quantity']} != {physical_sellable}"
            )
        if abs(sleeve["cost_basis"] - physical_cost) > 0.05:
            raise BacktestError(
                f"{trade_date} {code} 策略虚拟成本与组合持仓成本不平："
                f"{sleeve['cost_basis']:.4f} != {physical_cost:.4f}"
            )


def _assert_multi_strategy_cash_reconciliation(portfolio, sleeve_ledger, trade_date):
    """Reject negative/non-finite sleeve cash and reconcile it to physical cash."""
    total = 0.0
    for name, raw_cash in sleeve_ledger.cash_by_strategy.items():
        try:
            amount = float(raw_cash)
        except (TypeError, ValueError, OverflowError) as exc:
            raise BacktestError(
                f"{trade_date} 策略 {name} 虚拟现金不是有效数值"
            ) from exc
        if not isfinite(amount) or amount < -1e-8:
            raise BacktestError(
                f"{trade_date} 策略 {name} 虚拟现金为负数或非有限值：{raw_cash!r}"
            )
        total += amount
    try:
        physical_cash = float(portfolio.cash)
    except (TypeError, ValueError, OverflowError) as exc:
        raise BacktestError(
            f"{trade_date} 组合实盘现金不是有效数值"
        ) from exc
    if (
        not isfinite(total) or not isfinite(physical_cash)
        or physical_cash < -1e-8
        or abs(total - physical_cash) > 0.05
    ):
        raise BacktestError(
            f"{trade_date} 策略虚拟现金与组合实盘现金不平："
            f"{total:.2f} != {physical_cash:.2f}"
        )


def _load_factor_data(path, codes, start_date, end_date, strategy_name, *, source_bytes=None):
    "Load precomputed, date-stamped factor snapshots from CSV; never writes to DB."
    if not path:
        if strategy_name in ("mid_multi_factor", "mid_fundamental_trend"):
            raise BacktestError(
                f"策略 {strategy_name} 需要历史因子文件，请配置 backtest.factor_data_path"
            )
        return None

    from pathlib import Path

    factor_path = Path(path).expanduser()
    if source_bytes is None and not factor_path.is_file():
        raise BacktestError(f"找不到历史因子文件：{factor_path}")

    try:
        frame = pd.read_csv(
            BytesIO(source_bytes) if source_bytes is not None else factor_path,
            dtype={"code": "string"},
        )
    except Exception as exc:
        raise BacktestError(f"读取历史因子 CSV 失败：{exc}") from exc

    required = {"code", "trade_date"}
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"历史因子文件缺少字段：{sorted(missing)}")

    frame["code"] = frame["code"].astype("string").str.strip()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    if frame["code"].isna().any() or frame["code"].eq("").any():
        raise BacktestError("历史因子文件包含空股票代码")
    if frame["trade_date"].isna().any():
        raise BacktestError("历史因子文件包含无效 trade_date")

    fundamental_fields = {
        "roe", "profit_growth", "revenue_growth", "pe_ttm", "pb", "debt_ratio"
    }
    has_fundamentals = bool(fundamental_fields.intersection(frame.columns))
    if has_fundamentals and "report_publish_date" not in frame.columns:
        raise BacktestError(
            "历史因子包含基本面字段，但缺少 report_publish_date，拒绝使用以防未来数据泄漏"
        )
    if "report_publish_date" in frame.columns:
        frame["report_publish_date"] = pd.to_datetime(
            frame["report_publish_date"], errors="coerce"
        )
        if frame["report_publish_date"].isna().any():
            raise BacktestError("历史因子文件包含无效 report_publish_date")
        if (frame["report_publish_date"] >= frame["trade_date"]).any():
            raise BacktestError(
                "历史因子存在公告日期不早于因子交易日的记录；缺少公告时刻，无法确认收盘前可用，拒绝回测以防未来数据泄漏"
            )

    numeric_factor_fields = {
        "composite_score", "factor_count", "factor_coverage",
        "roe", "profit_growth", "revenue_growth", "pe_ttm",
        "pb", "debt_ratio",
    }
    for column in sorted(numeric_factor_fields.intersection(frame.columns)):
        raw = frame[column]
        numeric = pd.to_numeric(raw, errors="coerce")
        supplied = raw.notna() & raw.astype("string").str.strip().ne("")
        if (supplied & numeric.isna()).any():
            raise BacktestError(f"历史因子 {column} 包含非数值内容")
        finite = numeric.dropna().map(lambda value: pd.notna(value) and abs(float(value)) != float("inf"))
        if not finite.all():
            raise BacktestError(f"历史因子 {column} 包含无穷大数值")
        frame[column] = numeric
    if "factor_count" in frame.columns:
        values = frame["factor_count"].dropna()
        if ((values < 0) | (values % 1 != 0)).any():
            raise BacktestError("历史因子 factor_count 必须是非负整数")
    if "factor_coverage" in frame.columns:
        values = frame["factor_coverage"].dropna()
        if ((values < 0) | (values > 1)).any():
            raise BacktestError("历史因子 factor_coverage 必须在 [0, 1] 范围内")

    frame = frame[frame["code"].isin(codes)].copy()
    frame = frame[
        (frame["trade_date"].dt.date >= start_date)
        & (frame["trade_date"].dt.date <= end_date)
    ].copy()
    if frame.empty:
        raise BacktestError("历史因子文件在当前回测股票和日期范围内没有数据")
    if frame.duplicated(["code", "trade_date"]).any():
        duplicates = frame.loc[
            frame.duplicated(["code", "trade_date"], keep=False),
            ["code", "trade_date"],
        ].head(5)
        raise BacktestError(
            "历史因子存在重复 code + trade_date："
            + duplicates.to_dict("records").__repr__()
        )

    if strategy_name == "mid_multi_factor":
        needed = {"composite_score", "factor_count", "factor_coverage"}
        absent = needed - set(frame.columns)
        if absent:
            raise BacktestError(f"多因子策略缺少字段：{sorted(absent)}")
    elif strategy_name == "mid_fundamental_trend":
        needed = {
            "report_publish_date", "roe", "profit_growth",
            "revenue_growth", "pe_ttm",
        }
        absent = needed - set(frame.columns)
        if absent:
            raise BacktestError(f"基本面趋势策略缺少字段：{sorted(absent)}")

    frame = frame.sort_values(["code", "trade_date"]).reset_index(drop=True)
    return frame


def run_backtest(config, multi_strategy_config=None, *, checkpoint_path=None,
                 resume_from=None, checkpoint_every=1, run_id=None,
                 external_input_artifact_dir=None):
    """
    T日收盘生成信号，下一交易日开盘执行。
    历史行情通过 SQLite mode=ro 读取，不执行 schema 初始化。
    """
    if multi_strategy_config is not None and not isinstance(multi_strategy_config, MultiStrategyConfig):
        raise TypeError("multi_strategy_config 必须是 MultiStrategyConfig")
    if isinstance(checkpoint_every, bool) or not isinstance(checkpoint_every, int) or checkpoint_every <= 0:
        raise ValueError("checkpoint_every 必须是正整数")
    if resume_from is not None and checkpoint_path is None:
        checkpoint_path = resume_from
    if resume_from is not None and checkpoint_path is not None:
        if Path(resume_from).expanduser().resolve() != Path(checkpoint_path).expanduser().resolve():
            raise ValueError("续跑时 checkpoint_path 必须与 resume_from 指向同一检查点文件")
    if config.execution_adjust_type != "none" and not config.allow_adjusted_execution:
        raise BacktestError(
            "真实成交默认必须使用未复权行情（adjust_type='none'）。"
            "复权价格近似回测必须显式设置 allow_adjusted_execution=True。"
        )

    uses_ml_stock_pool = (
        config.strategy_name == "ml_stock_pool"
        or (
            multi_strategy_config is not None
            and any(spec.name == "ml_stock_pool" for spec in multi_strategy_config.strategies)
        )
    )
    if uses_ml_stock_pool and not (
        isinstance(run_id, str) and run_id.startswith(("opt-", "wf-"))
    ):
        from ashare.strategies.ml_stock_pool import clear_walk_forward_model_cache
        clear_walk_forward_model_cache()
    uses_pit_fundamentals = _config_requires_pit_fundamentals(config, multi_strategy_config)
    history_start = config.start_date - timedelta(days=365 * 5 if uses_pit_fundamentals else 400)
    external_csv_snapshots, external_csv_manifest = _capture_external_csv_inputs(
        config, artifact_root=external_input_artifact_dir,
    )
    from .data_loader import backtest_read_snapshot

    # All SQLite-backed inputs are read before releasing the transaction; the
    # CPU-heavy simulation and artifact persistence do not pin the WAL snapshot.
    with backtest_read_snapshot():
        signal_data = load_backtest_data(
            history_start, config.end_date, config.codes,
            config.source, config.signal_adjust_type,
            include_fundamentals=uses_pit_fundamentals,
            require_complete_quality=True,
        )
        execution_data = load_backtest_data(
            history_start, config.end_date, config.codes,
            config.source, config.execution_adjust_type,
            require_complete_quality=True,
        )
        signal_quality_evidence = signal_data.attrs.get("data_quality_evidence", {})
        execution_quality_evidence = execution_data.attrs.get("data_quality_evidence", {})
        pit_fundamental_evidence = signal_data.attrs.get(
            "point_in_time_fundamentals_evidence", {"status": "not_required"}
        )
        if (signal_quality_evidence.get("status") != "passed"
                or execution_quality_evidence.get("status") != "passed"):
            raise BacktestError("信号或执行行情缺少完整通过的数据质量证据，拒绝回测")
        if uses_pit_fundamentals and pit_fundamental_evidence.get("status") != "available":
            raise BacktestError("策略依赖的财务因子缺少完整 PIT 公告日期/报告期证据，拒绝回测")
        codes = sorted(set(signal_data["code"]) & set(execution_data["code"]))
        if not codes:
            raise BacktestError("信号行情与执行行情没有共同股票")
        signal_data = signal_data[signal_data.code.isin(codes)].copy()
        execution_data = execution_data[execution_data.code.isin(codes)].copy()

        calendar = load_calendar(config.start_date, config.end_date)
        metadata = load_stock_metadata(codes)
        benchmark_data = None
        benchmark_quality_evidence = {"status": "not_required"}
        if config.benchmark_code:
            benchmark_data = load_backtest_data(
                config.start_date, config.end_date, [config.benchmark_code],
                config.source, config.signal_adjust_type,
                require_complete_quality=True,
            )
            benchmark_quality_evidence = benchmark_data.attrs.get("data_quality_evidence", {})
            if benchmark_data.empty or benchmark_quality_evidence.get("status") != "passed":
                raise BacktestError("指定基准缺少完整行情或数据质量证据，拒绝计算基准/超额收益")
    # Master listing/delisting dates bound signal and execution observations.
    signal_data = _filter_listing_lifecycle(signal_data, metadata)
    execution_data = _filter_listing_lifecycle(execution_data, metadata)
    codes = sorted(set(signal_data["code"]) & set(execution_data["code"]))
    if not codes:
        raise BacktestError("上市生命周期过滤后没有可用的信号与执行行情")
    signal_data = signal_data[signal_data.code.isin(codes)].copy()
    execution_data = execution_data[execution_data.code.isin(codes)].copy()
    metadata = {code: metadata[code] for code in codes if code in metadata}
    status_data = load_security_status(
        config.security_status_path, codes, history_start, config.end_date,
        source_bytes=external_csv_snapshots.get('security_status_path'),
    )
    corporate_action_coverage = None
    if config.corporate_action_strict:
        corporate_action_coverage = validate_corporate_action_coverage(
            config.corporate_actions_path, codes,
            config.start_date, config.end_date,
        )
    corporate_actions = load_corporate_actions(
        config.corporate_actions_path, codes, history_start, config.end_date,
        expected_sha256=(
            corporate_action_coverage["csv_sha256"]
            if corporate_action_coverage is not None else None
        ),
        source_bytes=external_csv_snapshots.get('corporate_actions_path'),
    )
    if config.corporate_action_strict and corporate_actions is not None and (
        (corporate_actions.cash_per_share > 0)
        & corporate_actions.cash_ex_date.isna()
    ).any():
        raise BacktestError(
            "公司行为严格模式要求所有现金分红事件提供明确 cash_ex_date；"
            "请勿依赖下一交易日推定"
        )
    delisting_settlements = load_delisting_settlements(
        config.delisting_settlements_path, codes, config.start_date, config.end_date,
        source_bytes=external_csv_snapshots.get('delisting_settlements_path'),
    )
    security_reorganizations = load_security_reorganizations(
        config.security_reorganizations_path, codes, config.start_date, config.end_date,
        source_bytes=external_csv_snapshots.get('security_reorganizations_path'),
    )
    historical_price_limits = load_historical_price_limits(
        config.historical_price_limits_path, codes, history_start, config.end_date,
        source_bytes=external_csv_snapshots.get('historical_price_limits_path'),
    )
    historical_limit_rules = load_historical_limit_rules(
        config.historical_limit_rules_path, history_start, config.end_date,
        source_bytes=external_csv_snapshots.get('historical_limit_rules_path'),
    )
    historical_fee_schedules = load_historical_fee_schedules(
        config.historical_fee_schedule_path, config.start_date, config.end_date,
        source_bytes=external_csv_snapshots.get('historical_fee_schedule_path'),
    )
    validate_event_calendar_dates(
        calendar, config.start_date, config.end_date,
        corporate_actions=corporate_actions,
        delisting_settlements=delisting_settlements,
        security_reorganizations=security_reorganizations,
    )
    # All configured external CSV inputs were captured before loading.
    factor_source_bytes = external_csv_snapshots.get('factor_data_path')

    if multi_strategy_config is not None:
        if not isinstance(multi_strategy_config, MultiStrategyConfig):
            raise TypeError("multi_strategy_config 必须是 MultiStrategyConfig")
        factor_data_by_strategy = {
            spec.name: _load_factor_data(
                config.factor_data_path, codes, history_start,
                config.end_date, spec.name, source_bytes=factor_source_bytes,
            )
            for spec in multi_strategy_config.strategies
        }
        factor_data = next(
            (frame for frame in factor_data_by_strategy.values() if frame is not None),
            None,
        )
    else:
        factor_data_by_strategy = None
        factor_data = _load_factor_data(
            config.factor_data_path, codes, history_start,
            config.end_date, config.strategy_name,
            source_bytes=factor_source_bytes,
        )
    industry_data = load_industry_map(
        config.industry_data_path, codes, history_start, config.end_date,
        source_bytes=external_csv_snapshots.get('industry_data_path'),
    )
    industry_lookup = lambda code, day: industry_on_day(industry_data, code, day)

    # Fingerprint the actual in-memory input snapshot, not merely file paths or DB location.
    def _frame_fingerprint(frame):
        if frame is None:
            return None
        if not isinstance(frame, pd.DataFrame):
            raise BacktestError("内部输入指纹收到非 DataFrame 对象")
        digest = pd.util.hash_pandas_object(frame, index=True).values.tobytes()
        return {"columns": [str(c) for c in frame.columns], "rows": int(len(frame)),
                "sha256": __import__("hashlib").sha256(digest).hexdigest()}

    multi_manifest = None
    if multi_strategy_config is not None:
        multi_manifest = {
            "allocation_mode": multi_strategy_config.allocation_mode,
            "conflict_policy": multi_strategy_config.conflict_policy,
            "strategies": [
                {"name": spec.name, "weight": spec.weight, "params": spec.params,
                 "stock_pool": spec.stock_pool}
                for spec in multi_strategy_config.strategies
            ],
        }
    data_quality_evidence = {
        "status": "passed",
        "signal": signal_quality_evidence,
        "execution": execution_quality_evidence,
        "benchmark": benchmark_quality_evidence,
    }
    point_in_time_fundamentals_evidence = (
        pit_fundamental_evidence if uses_pit_fundamentals
        else {"status": "not_required", "reason": "所选策略规则未引用财务基本面字段"}
    )
    data_manifest = {
        "external_csv_inputs": external_csv_manifest,
        "data_quality_evidence": data_quality_evidence,
        "point_in_time_fundamentals_evidence": point_in_time_fundamentals_evidence,
        "signal_data": _frame_fingerprint(signal_data),
        "execution_data": _frame_fingerprint(execution_data),
        "calendar": [d.isoformat() for d in calendar],
        "stock_metadata": _frame_fingerprint(pd.DataFrame.from_dict(metadata, orient="index").sort_index()),
        "status_data": _frame_fingerprint(status_data),
        "corporate_actions": _frame_fingerprint(corporate_actions),
        "corporate_action_coverage": corporate_action_coverage,
        "delisting_settlements": _frame_fingerprint(delisting_settlements),
        "security_reorganizations": _frame_fingerprint(security_reorganizations),
        "historical_price_limits": _frame_fingerprint(historical_price_limits),
        "historical_limit_rules": _frame_fingerprint(historical_limit_rules),
        "historical_fee_schedules": _frame_fingerprint(historical_fee_schedules),
        "factor_data": ({name: _frame_fingerprint(frame) for name, frame in factor_data_by_strategy.items()}
                        if factor_data_by_strategy is not None else _frame_fingerprint(factor_data)),
        "industry_data": _frame_fingerprint(industry_data),
        "benchmark_data": _frame_fingerprint(benchmark_data),
    }
    data_fingerprint = fingerprint_payload(data_manifest)
    input_fingerprint = fingerprint_payload({
        "engine_semantics_version": ENGINE_SEMANTICS_VERSION,
        "config": asdict(config), "multi_strategy": multi_manifest,
        "data_manifest": data_manifest,
    })

    import ashare.strategies  # noqa: F401 - ensure built-in strategies are registered

    portfolio = Portfolio(config.initial_cash)
    strategy_weights = {}
    if multi_strategy_config is not None:
        specs = multi_strategy_config.strategies
        raw_weights = (
            [1.0] * len(specs)
            if multi_strategy_config.allocation_mode == "equal_weight"
            else [spec.weight for spec in specs]
        )
        normalized_weights = _normalized_positive_weights(raw_weights)
        strategy_weights = {
            spec.name: weight
            for spec, weight in zip(specs, normalized_weights)
        }
    sleeve_ledger = (
        StrategySleeveLedger(config.initial_cash, strategy_weights)
        if multi_strategy_config is not None else None
    )
    initial_strategy_cash = (
        sleeve_ledger.cash_snapshot() if sleeve_ledger is not None else {}
    )
    broker = SimulatedBroker(config, portfolio, metadata, historical_fee_schedules)
    risk_manager = RiskManager(RiskPolicy(
        stop_loss_pct=config.stop_loss_pct,
        take_profit_pct=config.take_profit_pct,
        trailing_stop_pct=config.trailing_stop_pct,
        max_holding_days=config.max_holding_days,
    ))
    execution_by_date = _decorate_execution_bars(
        execution_data, metadata, calendar, status_data,
        historical_price_limits, historical_limit_rules,
    )
    limit_bars = [
        bar for rows in execution_by_date.values() for bar in rows.values()
    ]
    verified_limit_bars = sum(1 for bar in limit_bars if bar.get("_limit_verified"))
    signal_dates = set(signal_data.trade_date.dt.date)
    pending = []
    equity_curve, daily_positions, warnings = [], [], []
    daily_risk_snapshots = []
    daily_strategy_equity = []
    if multi_strategy_config is not None:
        warnings.append(
            "多策略模式使用同一现金账户、同一真实持仓和同一模拟撮合器；策略袖套仅用于资金预算与归因。"
        )
        warnings.append(
            "多策略卖出信号及组合风控卖出均按当前虚拟持仓比例分摊；冲突策略决定同一证券最终方向。"
        )
    if status_data is None:
        warnings.append("未提供历史证券状态文件：退市事件/证券状态变更历史不可验证；回测优先使用日线快照中的历史 ST 与交易状态，缺失时按 unknown 阻止成交。")
    if corporate_actions is None:
        warnings.append("未提供公司行为文件：现金分红、送转股等未计入净值，遇到相关历史区间时回测收益可能失真。")
    elif config.corporate_action_strict:
        warnings.append(
            "公司行为严格模式已验证覆盖清单声明的证券和日期范围；"
            "清单是数据提供方完整性声明，不构成对上游事件事实准确性的独立证明。"
        )
    elif corporate_actions is not None and (
        (corporate_actions.cash_per_share > 0)
        & corporate_actions.cash_ex_date.isna()
    ).any():
        warnings.append(
            "部分现金分红事件未提供 cash_ex_date，按登记日后的首个本地交易日推定；"
            "请核对外部除息日资料，避免因交易日历覆盖缺失产生时点偏差。"
        )
    if industry_data is None:
        warnings.append("未提供行业分类文件：行业暴露统一计入“未分类”，行业集中度约束无法生效。")
    elif industry_data.attrs.get("static_mapping"):
        warnings.append("行业分类文件未提供 effective_from/effective_to，按静态分类处理；历史行业变更可能造成分类前视偏差。")
    if historical_limit_rules is not None:
        warnings.append("已启用历史涨跌幅规则 CSV；规则文件未覆盖的证券/日期将拒绝推断涨跌停价。")
    elif historical_price_limits is not None:
        warnings.append("已启用逐日历史涨跌停价 CSV；CSV 与行情数据库均无对应限价记录的日期将拒绝推断。")
    else:
        warnings.append("未提供逐日历史涨跌停价或历史规则文件；仅使用行情自带限价字段及旧版板块估算规则，历史制度变更可能未覆盖。")
    if historical_fee_schedules is None:
        warnings.append(
            "未提供历史费率 CSV：回测全区间使用配置中的固定佣金、印花税和过户费率；"
            "历史税费政策变化未自动重建。"
        )
    else:
        warnings.append(
            "已启用历史费率 CSV；每笔订单在首次成功成交时锁定当日费率，"
            "跨费率生效日的未完成订单后续部分成交沿用该订单费率。"
        )
    action_entitlements = {}
    action_log = []
    warned_stale_codes = set()
    warned_delisted_codes = set()
    warned_bonus_lock_codes = set()
    if config.signal_adjust_type != config.execution_adjust_type:
        warnings.append("信号与执行行情复权口径不同；未补齐公司行为数据前，价格口径可能存在偏差。")
    if config.execution_adjust_type != "none":
        warnings.append("本次使用复权价格近似成交，不代表真实历史成交价格。")
    if config.max_holding_days is not None:
        warnings.append("最大持仓期限按首次买入日后的交易日计数；加仓不会重置持仓期限。")

    start_calendar_index = 0
    resolved_run_id = run_id or f"ashare-{input_fingerprint[:20]}"
    if resume_from is not None:
        saved_state = BacktestCheckpointStore.load(resume_from)
        validated = validate_engine_checkpoint(
            saved_state, expected_fingerprint=input_fingerprint,
            expected_calendar_dates=calendar, expected_run_id=run_id,
        )
        resolved_run_id = validated["run_id"]
        restored = restore_backtest_checkpoint(
            validated["account_state"], portfolio, broker, sleeve_ledger,
        )
        runtime = validated["runtime_state"]
        start_calendar_index = validated["next_calendar_index"]
        expected_completed = validated["last_completed_date"]
        if start_calendar_index <= 0:
            raise BacktestError("引擎检查点必须位于至少一个完整交易日之后")
        if restored.get("current_date") != expected_completed:
            raise BacktestError("账户检查点日期与引擎游标不一致")

        # Validate the complete scheduler/account relationship before resuming.
        pending_ids = runtime.get("pending_order_ids")
        if not isinstance(pending_ids, list):
            raise BacktestError("检查点缺少待处理订单队列")
        if any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in pending_ids):
            raise BacktestError("检查点待处理订单编号必须是正整数")
        if len(pending_ids) != len(set(pending_ids)):
            raise BacktestError("检查点待处理订单队列存在重复编号")
        order_lookup = {order.order_id: order for order in broker.orders}
        if len(order_lookup) != len(broker.orders):
            raise BacktestError("Broker 检查点存在重复订单编号")
        try:
            pending = [order_lookup[order_id] for order_id in pending_ids]
        except KeyError as exc:
            raise BacktestError("检查点待处理订单无法与 Broker 订单账本对应") from exc
        active_ids = {
            order.order_id for order in broker.orders
            if order.status in ("pending", "partially_filled") and order.remaining_quantity > 0
        }
        if set(pending_ids) != active_ids:
            raise BacktestError("Broker 活跃订单与引擎待处理队列不一致")
        future_dates = set(calendar[start_calendar_index:])
        for order in pending:
            if order.execute_date <= calendar[start_calendar_index - 1] or order.execute_date not in future_dates:
                raise BacktestError(
                    f"检查点订单 {order.order_id} 执行日期不在剩余交易日历中：{order.execute_date}"
                )

        equity_curve = runtime.get("equity_curve")
        daily_positions = runtime.get("daily_positions")
        warnings = runtime.get("warnings")
        daily_risk_snapshots = runtime.get("daily_risk_snapshots")
        daily_strategy_equity = runtime.get("daily_strategy_equity")
        action_entitlements_raw = runtime.get("action_entitlements")
        action_log = runtime.get("action_log")
        if not isinstance(equity_curve, list) or not isinstance(daily_positions, list):
            raise BacktestError("检查点净值曲线或每日持仓记录格式无效")
        if not isinstance(daily_risk_snapshots, list) or not isinstance(daily_strategy_equity, list):
            raise BacktestError("检查点组合风险或策略净值记录格式无效")
        if any(not isinstance(row, dict) for row in daily_strategy_equity):
            raise BacktestError("检查点策略净值记录包含无效数据")
        expected_dates = [d.isoformat() for d in calendar[:start_calendar_index]]
        if any(row.get("trade_date") not in expected_dates for row in daily_strategy_equity):
            raise BacktestError("检查点策略净值日期超出已完成交易日范围")
        if not isinstance(warnings, list) or any(not isinstance(x, str) for x in warnings):
            raise BacktestError("检查点警告记录格式无效")
        if not isinstance(action_entitlements_raw, dict) or not isinstance(action_log, list):
            raise BacktestError("检查点公司行为状态格式无效")
        if len(equity_curve) != start_calendar_index or len(daily_risk_snapshots) != start_calendar_index:
            raise BacktestError("检查点累计净值/风险记录长度与交易日历游标不一致")
        if [row.get("trade_date") for row in equity_curve if isinstance(row, dict)] != expected_dates:
            raise BacktestError("检查点净值曲线日期与已完成交易日不一致")
        if [row.get("trade_date") for row in daily_risk_snapshots if isinstance(row, dict)] != expected_dates:
            raise BacktestError("检查点风险快照日期与已完成交易日不一致")
        if any(not isinstance(row, dict) for row in daily_positions + action_log):
            raise BacktestError("检查点持仓/公司行为日志包含无效记录")
        action_entitlements = {}
        for key, value in action_entitlements_raw.items():
            try:
                index = int(key)
            except (TypeError, ValueError) as exc:
                raise BacktestError("检查点公司行为权益索引无效") from exc
            if index < 0 or not isinstance(value, dict):
                raise BacktestError("检查点公司行为权益记录无效")
            action_entitlements[index] = dict(value)
        def _restore_warning_set(name):
            values = runtime.get(name)
            if not isinstance(values, list) or any(not isinstance(x, str) for x in values):
                raise BacktestError(f"检查点 {name} 格式无效")
            return set(values)
        warned_stale_codes = _restore_warning_set("warned_stale_codes")
        warned_delisted_codes = _restore_warning_set("warned_delisted_codes")
        warned_bonus_lock_codes = _restore_warning_set("warned_bonus_lock_codes")
        raw_watermarks = runtime.get("risk_high_watermarks")
        if not isinstance(raw_watermarks, dict):
            raise BacktestError("检查点风控高水位数据格式无效")
        risk_manager.high_watermarks = {}
        for code, value in raw_watermarks.items():
            price = float(value)
            if not str(code).strip() or not pd.notna(price) or price <= 0 or price == float("inf"):
                raise BacktestError("检查点风控高水位包含无效证券代码或价格")
            risk_manager.high_watermarks[str(code)] = price
        equity_curve = list(equity_curve)
        daily_positions = list(daily_positions)
        warnings = list(warnings)
        daily_risk_snapshots = list(daily_risk_snapshots)
        daily_strategy_equity = list(daily_strategy_equity)
        action_log = list(action_log)

    def _save_engine_checkpoint(next_index):
        if checkpoint_path is None:
            return
        if next_index % checkpoint_every != 0 and next_index != len(calendar):
            return
        current_date = calendar[next_index - 1] if next_index else None
        account_state = export_backtest_checkpoint(
            portfolio, broker, sleeve_ledger, current_date=current_date,
            scheduler_state={"pending_order_ids": [o.order_id for o in pending]},
        )
        runtime_state = {
            "pending_order_ids": [o.order_id for o in pending],
            "equity_curve": equity_curve,
            "daily_positions": daily_positions,
            "warnings": warnings,
            "daily_risk_snapshots": daily_risk_snapshots,
            "daily_strategy_equity": daily_strategy_equity,
            "action_entitlements": action_entitlements,
            "action_log": action_log,
            "warned_stale_codes": sorted(warned_stale_codes),
            "warned_delisted_codes": sorted(warned_delisted_codes),
            "warned_bonus_lock_codes": sorted(warned_bonus_lock_codes),
            "risk_high_watermarks": risk_manager.high_watermarks,
        }
        envelope = build_engine_checkpoint(
            account_state=account_state, next_calendar_index=next_index,
            calendar_dates=calendar, runtime_state=runtime_state,
            input_fingerprint=input_fingerprint, run_id=resolved_run_id,
        )
        BacktestCheckpointStore.save(checkpoint_path, envelope)

    for i in range(start_calendar_index, len(calendar)):
        day = calendar[i]
        day_exec = execution_by_date.get(day, {})
        portfolio.roll_trade_day()
        if sleeve_ledger is not None:
            sleeve_ledger.roll_trade_day()
            # A sleeve roll would otherwise unlock ex-date bonus entitlements;
            # reconcile its tradable quantity to the physical account's T+1 balance.
            for held_code, held_position in portfolio.positions.items():
                if held_position.pending_bonus_quantity > 0:
                    economic_quantity = held_position.quantity + held_position.pending_bonus_quantity
                    sleeve_ledger.reconcile_position(
                        held_code, economic_quantity,
                        held_position.average_cost * economic_quantity,
                        day, "bonus_shares_pending",
                        sellable_quantity=held_position.sellable_quantity,
                    )
        # Apply explicitly documented share-only code changes before matching.
        if security_reorganizations is not None:
            due_reorganizations = security_reorganizations[
                security_reorganizations.effective_date.dt.date == day
            ]
            for _, event in due_reorganizations.iterrows():
                source_code, target_code = str(event.source_code), str(event.target_code)
                # Outstanding record-date rights on the old code cannot be safely
                # remapped without issuer-specific legal terms; fail closed.
                unresolved = []
                if corporate_actions is not None:
                    for action_idx, action in corporate_actions.iterrows():
                        if str(action.code) != source_code:
                            continue
                        entitlement = action_entitlements.get(int(action_idx))
                        if entitlement is None:
                            continue
                        future_dates = [
                            action.cash_ex_date, action.cash_pay_date, action.share_credit_date,
                            action.share_ex_date, action.rights_pay_date, action.rights_credit_date,
                            action.split_effective_date,
                        ]
                        if any(pd.notna(d) and d.date() >= day for d in future_dates):
                            unresolved.append(str(action.event_id))
                if unresolved:
                    raise BacktestError(
                        f"证券变更 {event.event_id} 与原证券未结公司行为权益冲突：{unresolved}；"
                        "请先提供完成结算后的事件序列，系统拒绝猜测权益归属。"
                    )
                migrated = _publish_staged_account_state(
                    portfolio, sleeve_ledger,
                    lambda staged: staged.apply_share_exchange(
                        source_code, target_code, float(event.exchange_ratio),
                        float(event.fractional_cash_price), day,
                    ),
                    lambda ledger, outcome, staged: ledger.apply_share_exchange(
                        source_code, target_code, float(event.exchange_ratio),
                        int(outcome["target_quantity"]),
                        float(outcome["fractional_cash"]), day,
                        target_sellable_quantity=int(outcome.get("target_sellable_quantity", 0)),
                    ),
                )
                for queued in pending:
                    if queued.code == source_code and queued.remaining_quantity > 0:
                        queued.status = "cancelled"
                        queued.reject_reason = "证券代码变更/换股生效，旧代码订单取消"
                pending = [o for o in pending if not (o.code == source_code and o.remaining_quantity > 0)]
                action_log.append({
                    "event_id": str(event.event_id), "code": source_code,
                    "target_code": target_code, "date": day.isoformat(),
                    "type": "share_exchange", **migrated,
                })

        # Contractual delisting cash settlements are applied before order matching.
        if delisting_settlements is not None:
            due_settlements = delisting_settlements[delisting_settlements.settlement_date.dt.date == day]
            settled_codes = set()
            for _, settlement in due_settlements.iterrows():
                code = str(settlement.code)
                def _settle_sleeve_delisting(ledger, outcome, staged):
                    if outcome and outcome.get("quantity", 0) > 0:
                        ledger.register_forced_cash_settlement(
                            code, int(outcome["quantity"]),
                            float(outcome["cash_proceeds"]), day,
                            total_cost_basis=float(outcome["cost_basis"]),
                        )

                outcome = _publish_staged_account_state(
                    portfolio, sleeve_ledger,
                    lambda staged: staged.apply_delisting_cash_settlement(
                        code, float(settlement.cash_per_share), day
                    ),
                    _settle_sleeve_delisting,
                )
                if outcome and outcome.get("quantity", 0) > 0 and corporate_actions is not None:
                    for action_idx, action in corporate_actions.iterrows():
                        action_entitlement = action_entitlements.get(int(action_idx))
                        if (str(action.code) == code and action_entitlement is not None
                                and action_entitlement.get("shares_ex_adjusted", False)
                                and not action_entitlement.get("shares_credited", False)):
                            action_entitlement["shares_credited"] = True
                            action_entitlement["bonus_shares_quantity"] = 0
                            action_log.append({
                                "code": code, "date": day.isoformat(),
                                "type": "bonus_shares_included_in_delisting_settlement",
                            })
                settled_codes.add(code)
                action_log.append({
                    "code": code, "date": day.isoformat(),
                    "type": "delisting_cash_settlement", **(outcome or {"quantity": 0, "cash_proceeds": 0.0}),
                })
            if settled_codes:
                for queued in pending:
                    if queued.code in settled_codes and queued.remaining_quantity > 0:
                        queued.status = "cancelled"
                        queued.reject_reason = "退市现金结算已完成"
                pending = [queued for queued in pending if queued.code not in settled_codes]

        # Pay cash dividends and credit bonus shares from record-date entitlements.
        if corporate_actions is not None:
            for idx, event in corporate_actions.iterrows():
                code = str(event.code)
                key = int(idx)
                entitlement = action_entitlements.get(key)
                if entitlement is None:
                    continue
                cash_date = event.cash_pay_date.date() if pd.notna(event.cash_pay_date) else None
                share_date = event.share_credit_date.date() if pd.notna(event.share_credit_date) else None
                share_ex_date = resolve_share_ex_date(event, calendar)
                cash_ex_date = resolve_cash_ex_date(event, calendar)
                if (
                    cash_ex_date == day
                    and float(event.cash_per_share) > 0
                    and not entitlement.get("cash_accrued", False)
                ):
                    eligible_quantity = int(entitlement["quantity"])
                    if eligible_quantity > 0:
                        event_id = str(event.event_id)
                        def _register_sleeve_dividend(ledger, amount, staged):
                            if amount > 0:
                                allocations = ledger.register_cash_receivable(
                                    event_id, amount,
                                    entitlement.get("sleeve_quantities", {}),
                                    event.cash_pay_date.date(),
                                )
                                if abs(sum(allocations.values()) - amount) > 0.01:
                                    raise BacktestError(
                                        f"{code} 股利应收无法完整分配到策略袖套"
                                    )

                        receivable_amount = _publish_staged_account_state(
                            portfolio, sleeve_ledger,
                            lambda staged: staged.accrue_cash_dividend(
                                event_id, code, eligible_quantity,
                                float(event.cash_per_share), float(event.cash_tax_rate),
                                event.cash_pay_date.date(),
                            ),
                            _register_sleeve_dividend,
                        )
                        action_log.append({
                            "event_id": event_id, "code": code,
                            "date": day.isoformat(), "type": "cash_dividend_receivable",
                            "quantity": eligible_quantity,
                            "gross_amount": eligible_quantity * float(event.cash_per_share),
                            "tax_amount": eligible_quantity * float(event.cash_per_share) * float(event.cash_tax_rate),
                            "net_amount": receivable_amount,
                            "cash_ex_date": day.isoformat(),
                            "cash_pay_date": event.cash_pay_date.date().isoformat(),
                        })
                    entitlement["cash_accrued"] = True
                if (share_ex_date == day and float(event.share_ratio) > 0
                        and not entitlement.get("shares_ex_adjusted", False)):
                    before_position = portfolio.positions.get(code)
                    before_economic_quantity = (
                        before_position.quantity + before_position.pending_bonus_quantity
                        if before_position is not None else 0
                    )
                    def _reconcile_bonus_ex(ledger, shares, staged):
                        if code in staged.positions:
                            pos = staged.positions[code]
                            economic_quantity = pos.quantity + pos.pending_bonus_quantity
                            ledger.reconcile_position(
                                code, economic_quantity,
                                pos.average_cost * economic_quantity,
                                day, "bonus_shares_ex_date",
                                sellable_quantity=pos.sellable_quantity,
                            )

                    shares = _publish_staged_account_state(
                        portfolio, sleeve_ledger,
                        lambda staged: staged.apply_bonus_shares(
                            code, entitlement["quantity"], float(event.share_ratio),
                            day, sellable=False,
                        ),
                        _reconcile_bonus_ex,
                        risk_manager=risk_manager,
                        risk_action=lambda staged_risk, outcome, staged: (
                            staged_risk.adjust_price_scale(
                                code,
                                before_economic_quantity / (before_economic_quantity + outcome),
                            )
                            if outcome > 0 and before_economic_quantity > 0 else None
                        ),
                    )
                    entitlement["bonus_shares_quantity"] = shares
                    entitlement["shares_ex_adjusted"] = True
                    action_log.append({
                        "code": code, "date": day.isoformat(),
                        "type": "bonus_shares_ex_date",
                        "quantity": shares,
                        "share_credit_date": share_date.isoformat() if share_date else None,
                        "ex_date_inferred": pd.isna(getattr(event, "share_ex_date", None)),
                    })
                if cash_date == day and float(event.cash_per_share) > 0 and not entitlement.get("cash_paid", False):
                    gross_amount = float(entitlement["quantity"]) * float(event.cash_per_share)
                    tax_amount = gross_amount * float(event.cash_tax_rate)
                    event_id = str(event.event_id)
                    amount = 0.0
                    if int(entitlement.get("quantity", 0)) > 0:
                        def _settle_sleeve_dividend(ledger, amount, staged):
                            if amount > 0:
                                sleeve_amount = ledger.settle_cash_receivable(event_id, day)
                                if abs(sleeve_amount - amount) > 0.01:
                                    raise BacktestError(
                                        f"{code} 策略袖套派息金额与组合应收结算不平"
                                    )

                        amount = _publish_staged_account_state(
                            portfolio, sleeve_ledger,
                            lambda staged: staged.settle_cash_dividend(event_id, day),
                            _settle_sleeve_dividend,
                        )
                    entitlement["cash_paid"] = True
                    action_log.append({
                        "event_id": event_id, "code": code, "date": day.isoformat(),
                        "type": "cash_dividend", "gross_amount": gross_amount,
                        "tax_amount": tax_amount, "net_amount": amount,
                        "tax_rate": float(event.cash_tax_rate),
                    })
                if share_date == day and float(event.share_ratio) > 0 and not entitlement.get("shares_credited", False):
                    if not entitlement.get("shares_ex_adjusted", False):
                        raise BacktestError(
                            f"{code} 送转股到账前缺少除权日权益调整，拒绝直接补记股份"
                        )
                    def _reconcile_bonus_credit(ledger, shares, staged):
                        if code in staged.positions:
                            pos = staged.positions[code]
                            economic_quantity = pos.quantity + pos.pending_bonus_quantity
                            ledger.reconcile_position(
                                code, economic_quantity,
                                pos.average_cost * economic_quantity, day,
                                "bonus_shares_credit",
                                sellable_quantity=pos.sellable_quantity,
                            )

                    shares = _publish_staged_account_state(
                        portfolio, sleeve_ledger,
                        lambda staged: staged.credit_bonus_shares(
                            code, int(entitlement.get("bonus_shares_quantity", 0)), day
                        ),
                        _reconcile_bonus_credit,
                    )
                    entitlement["shares_credited"] = True
                    if shares > 0 and code in portfolio.positions:
                        _resize_pending_sell_orders_after_bonus(
                            pending, code, portfolio.positions[code], sleeve_ledger
                        )
                    action_log.append({"code": code, "date": day.isoformat(), "type": "bonus_shares_credit", "quantity": shares})
                rights_pay = event.rights_pay_date.date() if pd.notna(event.rights_pay_date) else None
                rights_credit = event.rights_credit_date.date() if pd.notna(event.rights_credit_date) else None
                if (rights_pay == day and float(event.rights_ratio) > 0
                        and bool(event.rights_subscribe) and not entitlement.get("rights_paid", False)):
                    paid = _publish_staged_account_state(
                        portfolio, sleeve_ledger,
                        lambda staged: staged.apply_rights_subscription(
                            code, entitlement["quantity"], float(event.rights_ratio),
                            float(event.rights_price), day,
                        ),
                        lambda ledger, outcome, staged: ledger.register_rights_payment(
                            float(outcome["cash_paid"]),
                            entitlement.get("sleeve_quantities", {}),
                            int(outcome["quantity"]),
                        ),
                    )
                    entitlement["rights_paid"] = True
                    entitlement["rights_quantity"] = paid["quantity"]
                    entitlement["rights_unit_cost"] = paid.get("unit_cost", float(event.rights_price))
                    action_log.append({"code": code, "date": day.isoformat(), "type": "rights_subscription_payment", **paid})
                if (rights_credit == day and entitlement.get("rights_paid", False)
                        and not entitlement.get("rights_credited", False)):
                    def _apply_sleeve_rights_credit(ledger, shares, staged):
                        if code in staged.positions:
                            unit_cost = float(
                                entitlement.get("rights_unit_cost", event.rights_price)
                            )
                            ledger.apply_rights_credit(
                                code, int(shares), int(shares) * unit_cost,
                                entitlement.get("sleeve_quantities", {}),
                            )
                            pos = staged.positions[code]
                            economic_quantity = pos.quantity + pos.pending_bonus_quantity
                            ledger.reconcile_position(
                                code, economic_quantity,
                                pos.average_cost * economic_quantity, day,
                                "rights_credit",
                                sellable_quantity=pos.sellable_quantity,
                            )

                    shares = _publish_staged_account_state(
                        portfolio, sleeve_ledger,
                        lambda staged: staged.apply_rights_credit(
                            code, int(entitlement.get("rights_quantity", 0)),
                            float(entitlement.get("rights_unit_cost", event.rights_price)), day,
                        ),
                        _apply_sleeve_rights_credit,
                    )
                    entitlement["rights_credited"] = True
                    action_log.append({"code": code, "date": day.isoformat(), "type": "rights_shares_credit", "quantity": shares})
                split_date = event.split_effective_date.date() if pd.notna(event.split_effective_date) else None
                if (split_date == day and float(event.split_ratio) != 1.0
                        and not entitlement.get("split_applied", False)):
                    unresolved_bonus = _unresolved_bonus_before_share_ratio_change(
                        corporate_actions, action_entitlements, code, day
                    )
                    if unresolved_bonus:
                        raise BacktestError(
                            f"{code} 拆并股与未到账送转权益重叠：{unresolved_bonus}；"
                            "请提供合并后的公司行为序列，系统拒绝猜测股份比例。"
                        )
                    unresolved_rights = _unresolved_rights_before_share_ratio_change(
                        corporate_actions, action_entitlements, code, day
                    )
                    if unresolved_rights:
                        raise BacktestError(
                            f"{code} 拆并股与未到账配股权益重叠：{unresolved_rights}；"
                            "请提供拆并股调整后的配股权益序列，系统拒绝按旧股数补记股份。"
                        )
                    def _apply_split_to_ledger(ledger, outcome, staged):
                        if code in staged.positions:
                            pos = staged.positions[code]
                            economic_quantity = pos.quantity + pos.pending_bonus_quantity
                            ledger.reconcile_position(
                                code, economic_quantity,
                                pos.average_cost * economic_quantity, day,
                                "split", sellable_quantity=pos.sellable_quantity,
                            )
                        else:
                            ledger.reconcile_position(code, 0, 0.0, day, "split")

                    adjusted = _publish_staged_account_state(
                        portfolio, sleeve_ledger,
                        lambda staged: staged.apply_share_ratio_adjustment(
                            code, float(event.split_ratio), day
                        ),
                        _apply_split_to_ledger,
                        risk_manager=risk_manager,
                        risk_action=lambda staged_risk, outcome, staged: (
                            staged_risk.adjust_price_scale(code, 1.0 / float(event.split_ratio))
                            if outcome["old_quantity"] > 0 and outcome["new_quantity"] > 0
                            else staged_risk.high_watermarks.pop(code, None)
                        ),
                    )
                    cancelled_orders = _cancel_pending_orders_for_share_ratio_change(
                        pending, code
                    )
                    entitlement["split_applied"] = True
                    action_log.append({
                        "code": code, "date": day.isoformat(),
                        "type": "split_or_consolidation",
                        "cancelled_pending_orders": cancelled_orders,
                        **adjusted,
                    })

        todays = [o for o in pending if o.execute_date == day]
        pending = [o for o in pending if o.execute_date != day]
        for order in todays:
            # A-share bonus-share rights remain attached to the record-date holder.
            # To avoid corrupting average-cost accounting before shares are credited,
            # defer new orders in that security until the credit session.
            restriction_date = None
            if corporate_actions is not None:
                for idx, event in corporate_actions.iterrows():
                    entitlement = action_entitlements.get(int(idx))
                    credit_date = event.share_credit_date.date() if pd.notna(event.share_credit_date) else None
                    if (str(event.code) == order.code and entitlement is not None
                            and entitlement.get("quantity", 0) > 0
                            and float(event.share_ratio) > 0 and credit_date and day < credit_date
                            and not entitlement.get("shares_credited", False)):
                        restriction_date = credit_date if restriction_date is None else max(restriction_date, credit_date)
            if restriction_date is not None:
                eligible_day = next((d for d in calendar if d >= restriction_date), None)
                if eligible_day is None:
                    order.status = "expired"
                    order.reject_reason = "回测区间结束前股份权益未到账，订单过期"
                    continue
                order.execute_date = eligible_day
                pending.append(order)
                if order.code not in warned_bonus_lock_codes:
                    warnings.append(
                        f"{order.code} 存在已登记但尚未到账的送转股权益，订单延迟至股份到账后的首个交易日。"
                    )
                    warned_bonus_lock_codes.add(order.code)
                continue
            order_bar = day_exec.get(order.code)
            if order_bar is None and status_data is not None:
                historical_status = status_on_day(status_data, order.code, day)
                if historical_status is not None:
                    order_bar = {"security_status": historical_status["status"]}
                else:
                    order_bar = {"security_status": "unknown"}
            pre_fill_position = portfolio.positions.get(order.code)
            pre_fill_cost_basis = (
                float(pre_fill_position.average_cost)
                * int(pre_fill_position.quantity + pre_fill_position.pending_bonus_quantity)
                if pre_fill_position is not None else None
            )
            fill = _execute_order_transactionally(
                broker, order, order_bar, day, sleeve_ledger,
                pre_fill_cost_basis,
            )
            if order.remaining_quantity > 0:
                if order_bar is not None and order_bar.get("security_status") == "delisted":
                    order.status = "cancelled"
                    order.reject_reason = "证券已退市，订单终止，不再跨日重试"
                elif not config.cancel_unfilled_orders_daily and i + 1 < len(calendar):
                    order.status = "partially_filled" if order.filled_quantity else "pending"
                    order.execute_date = calendar[i + 1]
                    pending.append(order)
                else:
                    order.status = "cancelled"
                    if not order.reject_reason:
                        order.reject_reason = "当日未成交余量按配置取消"

        if corporate_actions is not None:
            for idx, event in corporate_actions.iterrows():
                if event.record_date.date() == day:
                    pos = portfolio.positions.get(str(event.code))
                    sleeve_quantities = {}
                    if sleeve_ledger is not None:
                        sleeve_quantities = {
                            row["strategy_name"]: int(row["quantity"])
                            for row in sleeve_ledger.snapshot()
                            if row["code"] == str(event.code)
                        }
                    eligible_quantity = (
                        pos.quantity + pos.pending_bonus_quantity
                        if pos is not None else 0
                    )
                    action_entitlements[int(idx)] = {
                        "quantity": eligible_quantity,
                        "average_cost": pos.average_cost if pos is not None else 0.0,
                        "sleeve_quantities": sleeve_quantities,
                        "cash_paid": False,
                        "cash_accrued": False,
                        "shares_credited": False,
                        "shares_ex_adjusted": False,
                        "bonus_shares_quantity": 0,
                        "rights_paid": False,
                        "rights_credited": False,
                        "split_applied": False,
                        "rights_quantity": 0,
                    }
        prices = {code: float(bar["close"]) for code, bar in day_exec.items()}
        day_statuses = {}
        for code in portfolio.positions:
            hist_status = status_on_day(status_data, code, day)
            if hist_status is not None:
                day_statuses[code] = hist_status["status"]
            elif status_data is not None:
                day_statuses[code] = "unknown"
        valuation = portfolio.mark_to_market(prices, trade_date=day, statuses=day_statuses)
        if sleeve_ledger is not None:
            sleeve_prices = dict(prices)
            for held_code, held_position in portfolio.positions.items():
                sleeve_prices.setdefault(held_code, held_position.last_price)
            sleeve_day = sleeve_ledger.equity_snapshot(sleeve_prices, day)
            daily_strategy_equity.extend(sleeve_day)
            _assert_multi_strategy_cash_reconciliation(
                portfolio, sleeve_ledger, day
            )
            sleeve_market_total = sum(row["market_value"] for row in sleeve_day)
            sleeve_receivables_total = sleeve_ledger.total_dividend_receivables()
            if abs(sleeve_receivables_total - valuation["dividend_receivables"]) > 0.05:
                raise BacktestError(
                    "策略虚拟股利应收与组合股利应收不平："
                    f"{sleeve_receivables_total:.2f} != {valuation['dividend_receivables']:.2f}"
                )
            if abs(sleeve_market_total - valuation["market_value"]) > 0.05:
                raise BacktestError(
                    f"策略虚拟持仓市值与组合实盘持仓市值不平："
                    f"{sleeve_market_total:.2f} != {valuation['market_value']:.2f}"
                )
            _assert_multi_strategy_reconciliation(portfolio, sleeve_ledger, day)
        for position in portfolio.snapshot():
            code = position["code"]
            if position["stale_sessions"] >= config.stale_price_warning_sessions and code not in warned_stale_codes:
                warnings.append(
                    f"{code} 持仓连续 {position['stale_sessions']} 个交易日没有新收盘价，净值按最后有效价格暂估。"
                )
                warned_stale_codes.add(code)
            if position["valuation_status"] == "delisted" and code not in warned_delisted_codes:
                warnings.append(
                    f"{code} 已标记退市但没有到期的现金结算记录；持仓按最后有效价格暂估，不代表可实现价值。"
                )
                warned_delisted_codes.add(code)
        equity_curve.append({"trade_date": day.isoformat(), **valuation})
        today_positions = portfolio.snapshot()
        for position in today_positions:
            position["industry"] = industry_lookup(position["code"], day)
        daily_positions.extend(
            {"trade_date": day.isoformat(), **p} for p in today_positions
        )
        daily_risk_snapshots.append(
            build_daily_risk_snapshot(day, valuation, today_positions, industry_lookup)
        )

        if i >= len(calendar) - 1:
            _save_engine_checkpoint(i + 1)
            continue
        next_day = calendar[i + 1]

        pending_codes = {order.code for order in pending if order.remaining_quantity > 0}
        holding_sessions = _holding_session_counts(
            portfolio.positions, calendar, day
        )
        risk_exits = risk_manager.evaluate_close(
            portfolio.positions, prices, day, holding_sessions
        )
        queued_sell_codes = set()
        for code, reason in risk_exits.items():
            current_status = status_on_day(status_data, code, day)
            if current_status is not None and current_status["status"] != "active":
                continue
            if status_data is not None and current_status is None:
                continue
            if code in pending_codes:
                continue
            pos = portfolio.positions.get(code)
            if pos and pos.quantity > 0:
                order = broker.submit_market_order(
                    code, "sell", day, next_day, pos.quantity, reason
                )
                order.attribution = {
                    "signal_source": "portfolio_risk_manager",
                    "strategy_names": [],
                    "signal_date": day.isoformat(),
                    "execute_date": next_day.isoformat(),
                    "signal_reason": reason,
                    "strategy_version_ref": None,
                }
                pending.append(order)
                queued_sell_codes.add(code)

        if day not in signal_dates:
            _save_engine_checkpoint(i + 1)
            continue
        history = signal_data[signal_data.trade_date.dt.date <= day].copy()
        if history.empty:
            _save_engine_checkpoint(i + 1)
            continue

        current_positions = [
            {"code": code, "quantity": position.quantity}
            for code, position in portfolio.positions.items()
            if position.quantity > 0
        ]
        if multi_strategy_config is None:
            factor_history = None
            if factor_data is not None:
                factor_history = factor_data[factor_data["trade_date"].dt.date <= day].copy()
            context = StrategyContext(
                signal_date=day, execute_date=next_day, market_data=history,
                factor_data=factor_history, stock_pool=config.stock_pool or codes,
                metadata={
                    "backtest": True, "factor_data_loaded": factor_data is not None,
                    "positions": current_positions,
                },
            )
            result = run_strategy(
                config.strategy_name, context, params=config.strategy_params,
                apply_risk_filter=False,
            )
            raw_signals = result.signals
            for signal in raw_signals:
                if not isinstance(signal.metadata, dict):
                    signal.metadata = {}
                signal.metadata.setdefault("strategy_name", config.strategy_name)
                if config.strategy_version_ref is not None:
                    signal.metadata.setdefault("strategy_version_ref", config.strategy_version_ref)
            signal_allocations = {}
        else:
            signals_by_strategy = {}
            for spec in multi_strategy_config.strategies:
                strategy_factor_data = factor_data_by_strategy.get(spec.name)
                factor_history = (
                    strategy_factor_data[
                        strategy_factor_data["trade_date"].dt.date <= day
                    ].copy() if strategy_factor_data is not None else None
                )
                pool = list(spec.stock_pool or config.stock_pool or codes)
                pool = [code for code in pool if code in codes]
                if not pool:
                    signals_by_strategy[spec.name] = []
                    continue
                if sleeve_ledger is None:
                    raise BacktestError("多策略规则执行缺少策略虚拟持仓账本")
                strategy_positions = sleeve_ledger.positions_for_strategy(spec.name)
                context = StrategyContext(
                    signal_date=day, execute_date=next_day, market_data=history,
                    factor_data=factor_history, stock_pool=pool,
                    metadata={
                        "backtest": True, "factor_data_loaded": strategy_factor_data is not None,
                        "multi_strategy": True, "strategy_name": spec.name,
                        "positions": strategy_positions,
                    },
                )
                result = run_strategy(
                    spec.name, context, params=dict(spec.params), apply_risk_filter=False,
                )
                for sig in result.signals:
                    if sig.signal_date != day or sig.execute_date != next_day:
                        raise BacktestError(f"策略 {spec.name} 信号日期或执行日期与回测时钟不一致")
                    if not isinstance(sig.metadata, dict):
                        sig.metadata = {}
                    sig.metadata.setdefault("strategy_name", spec.name)
                signals_by_strategy[spec.name] = result.signals
            conflict_specs = multi_strategy_config.strategies
            if multi_strategy_config.allocation_mode == "equal_weight":
                from ashare.backtest.multi_strategy import StrategySpec
                conflict_specs = tuple(
                    StrategySpec(
                        name=spec.name, weight=1.0, params=spec.params,
                        stock_pool=spec.stock_pool,
                    )
                    for spec in multi_strategy_config.strategies
                )
            merged_signals = resolve_signal_conflicts(
                signals_by_strategy, conflict_specs,
                conflict_policy=multi_strategy_config.conflict_policy,
            )
            raw_signals = merged_signals
            signal_allocations = {
                signal.code: dict(signal.strategy_allocations) for signal in merged_signals
            }

        for sig in raw_signals:
            if sig.signal_date != day or sig.execute_date != next_day:
                raise BacktestError("策略信号日期或执行日期与回测时钟不一致")

        eligible_signals = []
        for sig in raw_signals:
            historical_status = status_on_day(status_data, sig.code, day)
            if status_data is not None and historical_status is None:
                continue
            if historical_status is not None and historical_status["status"] != "active":
                continue
            bonus_locked = False
            if corporate_actions is not None:
                for idx, event in corporate_actions.iterrows():
                    entitlement = action_entitlements.get(int(idx))
                    credit_date = event.share_credit_date.date() if pd.notna(event.share_credit_date) else None
                    if (str(event.code) == sig.code and entitlement is not None
                            and entitlement.get("quantity", 0) > 0
                            and float(event.share_ratio) > 0 and credit_date and day < credit_date
                            and not entitlement.get("shares_credited", False)):
                        bonus_locked = True
                        break
            if bonus_locked:
                if sig.code not in warned_bonus_lock_codes:
                    warnings.append(
                        f"{sig.code} 存在已登记但尚未到账的送转股权益，到账前暂停生成新交易信号。"
                    )
                    warned_bonus_lock_codes.add(sig.code)
                continue
            if sig.action != "buy":
                eligible_signals.append(sig)
                continue
            meta = metadata.get(sig.code, {})
            listing_date = meta.get("listing_date")
            if not listing_date:
                continue
            try:
                listing_day = pd.to_datetime(listing_date).date()
                sessions = signal_data[
                    (signal_data["code"] == sig.code)
                    & (signal_data["trade_date"].dt.date >= listing_day)
                    & (signal_data["trade_date"].dt.date <= day)
                ]["trade_date"].dt.date.nunique()
            except (TypeError, ValueError):
                continue
            if sessions >= config.min_listing_days:
                eligible_signals.append(sig)

        volatility_by_code = estimate_annualized_volatility(
            history, config.volatility_lookback
        ) if config.position_sizing_mode == "risk_budget" else {}
        current_industry_exposure = {}
        if valuation["equity"] > 0:
            for position in portfolio.snapshot():
                industry = industry_lookup(position["code"], day)
                current_industry_exposure[industry] = (
                    current_industry_exposure.get(industry, 0.0)
                    + float(position["market_value"]) / valuation["equity"]
                )
        industry_by_code = {sig.code: industry_lookup(sig.code, day) for sig in eligible_signals}
        quantities = target_quantities(
            eligible_signals, valuation["equity"], prices, portfolio.cash,
            config.max_position, config.max_single_weight, config.lot_size,
            sizing_mode=config.position_sizing_mode,
            volatility_by_code=volatility_by_code,
            risk_budget_per_position=config.risk_budget_per_position,
            industry_by_code=industry_by_code,
            current_industry_exposure=current_industry_exposure,
            max_industry_weight=config.max_industry_weight if industry_data is not None else 1.0,
            current_portfolio_exposure=(
                valuation["market_value"] / valuation["equity"]
                if valuation["equity"] > 0 else 0.0
            ),
        )

        remaining_strategy_budget = {}
        if sleeve_ledger is not None:
            used_by_strategy = {name: 0.0 for name in strategy_weights}
            for sleeve in sleeve_ledger.snapshot():
                px = prices.get(sleeve["code"])
                if px is None:
                    held = portfolio.positions.get(sleeve["code"])
                    px = held.last_price if held is not None else 0.0
                used_by_strategy[sleeve["strategy_name"]] = (
                    used_by_strategy.get(sleeve["strategy_name"], 0.0)
                    + int(sleeve["quantity"]) * float(px or 0.0)
                )
            # Unfilled buy remainders reserve their originating strategy budgets.
            for queued_order in pending:
                if queued_order.side != "buy" or queued_order.remaining_quantity <= 0:
                    continue
                queued_allocations = getattr(queued_order, "strategy_allocations", {})
                queued_price = prices.get(queued_order.code)
                if queued_price is None:
                    held = portfolio.positions.get(queued_order.code)
                    queued_price = held.last_price if held is not None else 0.0
                for name, weight in queued_allocations.items():
                    used_by_strategy[name] = (
                        used_by_strategy.get(name, 0.0)
                        + queued_order.remaining_quantity * float(queued_price or 0.0) * float(weight)
                    )
            remaining_strategy_budget = {
                name: min(
                    max(0.0, valuation["equity"] * weight - used_by_strategy.get(name, 0.0)),
                    max(0.0, sleeve_ledger.cash_by_strategy.get(name, 0.0)),
                )
                for name, weight in strategy_weights.items()
            }
        reserved_strategy_budget = {name: 0.0 for name in strategy_weights}

        for sig in eligible_signals:
            if sig.code in queued_sell_codes or sig.code in pending_codes:
                continue
            if sig.action == "sell":
                pos = portfolio.positions.get(sig.code)
                if pos and pos.sellable_quantity:
                    if sleeve_ledger is None:
                        sell_quantity = int(pos.sellable_quantity)
                        sell_names = None
                    else:
                        sell_names = tuple(signal_allocations.get(sig.code, {}).keys())
                        requested = sleeve_ledger.sellable_quantity(sig.code, sell_names)
                        # A-share odd lots may be sold only when liquidating the
                        # entire physical position; partial sleeve exits use full lots.
                        if requested >= int(pos.sellable_quantity):
                            sell_quantity = int(pos.sellable_quantity)
                        else:
                            sell_quantity = (
                                requested // config.lot_size * config.lot_size
                            )
                    if sell_quantity > 0:
                        order = broker.submit_market_order(
                            sig.code, "sell", day, next_day, sell_quantity, sig.reason,
                        )
                        sell_strategy_names = (
                            list(sell_names) if sell_names is not None
                            else [config.strategy_name]
                        )
                        order.attribution = _signal_order_attribution(
                            sig, strategy_names=sell_strategy_names,
                            strategy_version_ref=config.strategy_version_ref,
                        )
                        if sleeve_ledger is not None:
                            order.strategy_sell_names = sell_names
                        pending.append(order)
            elif sig.action == "buy" and sig.code in quantities:
                if sleeve_ledger is None and sig.code in portfolio.positions:
                    continue
                quantity = int(quantities[sig.code])
                allocations = None
                if sleeve_ledger is not None:
                    price = float(prices.get(sig.code) or 0.0)
                    if price <= 0:
                        continue
                    existing_position = portfolio.positions.get(sig.code)
                    existing_value = (
                        float(existing_position.market_value)
                        if existing_position is not None else 0.0
                    )
                    single_stock_room = max(
                        0.0, valuation["equity"] * config.max_single_weight - existing_value
                    )
                    quantity = min(
                        quantity,
                        int(single_stock_room / price) // config.lot_size * config.lot_size,
                    )
                    if quantity <= 0:
                        continue
                    contributors = signal_allocations.get(sig.code, {})
                    capacities = {}
                    for name in contributors:
                        budget_left = max(
                            0.0, remaining_strategy_budget.get(name, 0.0)
                            - reserved_strategy_budget.get(name, 0.0),
                        )
                        capacities[name] = int(budget_left / price) // config.lot_size * config.lot_size
                    allocated = allocate_capped_lots(
                        quantity, contributors, capacities, config.lot_size,
                    )
                    quantity = sum(allocated.values())
                    if quantity <= 0:
                        continue
                    allocations = {name: qty / quantity for name, qty in allocated.items()}
                    for name, qty in allocated.items():
                        reserved_strategy_budget[name] = (
                            reserved_strategy_budget.get(name, 0.0) + qty * price
                        )
                order = broker.submit_market_order(
                    sig.code, "buy", day, next_day, quantity, sig.reason,
                )
                buy_strategy_names = (
                    list((signal_allocations.get(sig.code) or {}).keys())
                    if sleeve_ledger is not None else [config.strategy_name]
                )
                order.attribution = _signal_order_attribution(
                    sig, strategy_names=buy_strategy_names,
                    strategy_version_ref=config.strategy_version_ref,
                )
                if sleeve_ledger is not None:
                    order.strategy_allocations = allocations
                    order.strategy_contributors = tuple(allocations)
                pending.append(order)

        _save_engine_checkpoint(i + 1)

    for order in pending:
        if order.remaining_quantity > 0:
            order.status = "expired"
            if not order.reject_reason:
                order.reject_reason = "回测区间结束，订单仍有未成交余量"

    _assert_no_unresolved_delisted_positions(
        portfolio, metadata=metadata, end_date=config.end_date
    )

    if not equity_curve:
        raise BacktestError("回测区间没有可用净值记录")
    metrics = calculate_performance(
        equity_curve, portfolio.realized_trades, config.initial_cash,
        fills=broker.fills,
    )
    benchmark_metrics = compare_benchmark(equity_curve, benchmark_data)
    metrics.update({
        "benchmark_return": benchmark_metrics["benchmark_return"],
        "strategy_aligned_return": benchmark_metrics["strategy_aligned_return"],
        "excess_return": benchmark_metrics["excess_return"],
        "benchmark_correlation": benchmark_metrics["correlation"],
        "benchmark_aligned_sessions": benchmark_metrics["aligned_sessions"],
    })
    portfolio_risk = summarize_portfolio_risk(daily_risk_snapshots)
    trade_attribution = build_trade_attribution(portfolio.realized_trades, industry_lookup)
    if config.benchmark_code and benchmark_metrics["benchmark_return"] is None:
        warnings.append("基准行情不足或与策略净值日期没有足够交集，未计算基准比较指标。")

    return BacktestResult(
        strategy_name=(
            "multi_strategy" if multi_strategy_config is not None else config.strategy_name
        ),
        start_date=config.start_date,
        end_date=config.end_date,
        initial_cash=config.initial_cash,
        final_equity=equity_curve[-1]["equity"],
        **metrics,
        equity_curve=equity_curve,
        trades=portfolio.realized_trades,
        orders=[o.__dict__.copy() for o in broker.orders],
        daily_positions=daily_positions,
        warnings=warnings,
        metadata={
            "run_id": resolved_run_id,
            "engine_semantics_version": ENGINE_SEMANTICS_VERSION,
            "input_fingerprint": input_fingerprint,
            "data_fingerprint": data_fingerprint,
            "data_manifest": data_manifest,
            "data_quality_passed": True,
            "data_quality_mode": "complete_passed",
            "data_quality_evidence": data_quality_evidence,
            "point_in_time_fundamentals": (
                not uses_pit_fundamentals
                or (
                    not signal_data.empty
                    and "_pit_fundamental_snapshot_available" in signal_data.columns
                    and signal_data["_pit_fundamental_snapshot_available"]
                        .fillna(False).eq(True).all()
                )
            ),
            "point_in_time_fundamentals_status": point_in_time_fundamentals_evidence["status"],
            "point_in_time_fundamentals_evidence": point_in_time_fundamentals_evidence,
            "external_input_manifest": external_csv_manifest,
            "ending_cash": float(portfolio.cash),
            "ending_dividend_receivables": float(portfolio.total_dividend_receivables),
            "source": config.source,
            "signal_adjust_type": config.signal_adjust_type,
            "execution_adjust_type": config.execution_adjust_type,
            "benchmark_code": config.benchmark_code,
            "factor_data_path": config.factor_data_path,
            "security_status_path": config.security_status_path,
            "security_status_rows": 0 if status_data is None else len(status_data),
            "corporate_actions_path": config.corporate_actions_path,
            "corporate_actions_rows": 0 if corporate_actions is None else len(corporate_actions),
            "corporate_action_features": ["cash_dividend_receivable", "cash_dividend_withholding", "bonus_shares", "rights_subscription", "rights_share_credit", "split_consolidation", "share_only_security_exchange"],
            "corporate_action_log": action_log,
            "delisting_settlements_path": config.delisting_settlements_path,
            "security_reorganizations_path": config.security_reorganizations_path,
            "security_reorganization_rows": 0 if security_reorganizations is None else len(security_reorganizations),
            "delisting_settlement_rows": 0 if delisting_settlements is None else len(delisting_settlements),
            "historical_price_limits_path": config.historical_price_limits_path,
            "historical_price_limit_rows": 0 if historical_price_limits is None else len(historical_price_limits),
            "historical_limit_rules_path": config.historical_limit_rules_path,
            "historical_limit_rule_rows": 0 if historical_limit_rules is None else len(historical_limit_rules),
            "historical_fee_schedule_path": config.historical_fee_schedule_path,
            "historical_fee_schedule_rows": 0 if historical_fee_schedules is None else len(historical_fee_schedules),
            "historical_fee_schedule_sources": (
                sorted(historical_fee_schedules.source.dropna().astype(str).unique().tolist())
                if historical_fee_schedules is not None else []
            ),
            "verified_limit_bars": verified_limit_bars,
            "unverified_limit_bars": len(limit_bars) - verified_limit_bars,
            "stale_price_warning_sessions": config.stale_price_warning_sessions,
            "stale_valuation_positions": [p for p in portfolio.snapshot() if p["stale_sessions"] > 0],
            "factor_data_rows": (
                sum(len(frame) for frame in factor_data_by_strategy.values() if frame is not None)
                if multi_strategy_config is not None
                else (0 if factor_data is None else len(factor_data))
            ),
            "factor_data_access": "csv read-only" if factor_data is not None else "not configured",
            "multi_strategy_enabled": multi_strategy_config is not None,
            "multi_strategy_names": (
                [spec.name for spec in multi_strategy_config.strategies]
                if multi_strategy_config is not None else []
            ),
            "multi_strategy_conflict_policy": (
                multi_strategy_config.conflict_policy
                if multi_strategy_config is not None else None
            ),
            "multi_strategy_allocation_mode": (
                multi_strategy_config.allocation_mode
                if multi_strategy_config is not None else None
            ),
            "strategy_sleeve_positions": (
                sleeve_ledger.snapshot() if sleeve_ledger is not None else []
            ),
            "strategy_attribution": (
                build_strategy_attribution(sleeve_ledger.realized)
                if sleeve_ledger is not None else []
            ),
            "strategy_realized_fills": (
                list(sleeve_ledger.realized) if sleeve_ledger is not None else []
            ),
            "strategy_cash": (
                sleeve_ledger.cash_snapshot() if sleeve_ledger is not None else {}
            ),
            "strategy_equity_curve": daily_strategy_equity,
            "strategy_equity_summary": (
                build_strategy_equity_summary(daily_strategy_equity, initial_strategy_cash)
                if sleeve_ledger is not None else []
            ),
            "benchmark": benchmark_metrics,
            "industry_data_path": config.industry_data_path,
            "industry_mapping_rows": 0 if industry_data is None else len(industry_data),
            "position_sizing_mode": config.position_sizing_mode,
            "risk_budget_per_position": config.risk_budget_per_position,
            "volatility_lookback": config.volatility_lookback,
            "max_industry_weight": config.max_industry_weight,
            "daily_portfolio_risk": daily_risk_snapshots,
            "portfolio_risk": portfolio_risk,
            "trade_attribution_by_industry": trade_attribution,
            "calendar_sessions": len(calendar),
            "fill_count": len(broker.fills),
            "max_participation_rate": config.max_participation_rate,
            "partial_fill_order_count": sum(1 for o in broker.orders if o.filled_quantity > 0 and o.remaining_quantity > 0),
            "database_access": "sqlite read-only",
            "note": (
                "已加入日成交量参与率限制、部分成交、历史状态 CSV、除息日股利应收与派息日结算、送转股权益冻结/到账、退市现金结算 CSV 和陈旧价格估值标记；"
                "仍不支持配股、复杂重组、无现金结算资料的退市补偿、真实盘口排队及税务差异；历史涨跌幅规则需由可信 CSV 提供。"
                "日线 OHLC 模拟不能还原逐笔成交，不可直接作为实盘绩效结论。"
                "行业约束和归因依赖用户提供的行业分类 CSV；risk_budget 使用历史收盘收益率估算波动率。"
            ),
        },
    )


def run_multi_strategy_backtest(config, multi_strategy_config, *, checkpoint_path=None,
                                resume_from=None, checkpoint_every=1, run_id=None,
                                external_input_artifact_dir=None):
    """Run multiple strategies in one shared cash/position/broker account.

    All strategies generate T-close signals; one consolidated order per security
    is executed by the existing broker on the next session. The physical portfolio
    remains authoritative; the sleeve ledger tracks attribution only.
    """
    if not isinstance(multi_strategy_config, MultiStrategyConfig):
        raise TypeError("multi_strategy_config 必须是 MultiStrategyConfig")
    return run_backtest(
        config, multi_strategy_config=multi_strategy_config,
        checkpoint_path=checkpoint_path, resume_from=resume_from,
        checkpoint_every=checkpoint_every, run_id=run_id,
        external_input_artifact_dir=external_input_artifact_dir,
    )
