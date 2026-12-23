"""Verified daily mark-to-market NAV for model shadow rollouts.

The service rebuilds historical cash and positions from immutable paper ledger
and fill rows. It never carries stale prices forward. Unsupported corporate
actions or missing/ambiguous quality-approved prices fail closed.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Mapping

from sqlalchemy import text

from ashare.ml.model_lifecycle import ModelLifecycleError


MIN_NAV_OBSERVATIONS = 20


def _as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def calculate_nav_metrics(rows: Iterable[Mapping], *, closed_trades: int) -> dict:
    """Calculate net return, annualized Sharpe and maximum drawdown."""
    try:
        ordered = sorted(rows, key=lambda item: _as_date(item["trade_date"]))
        dates = [_as_date(item["trade_date"]) for item in ordered]
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ModelLifecycleError("净值交易日期序列无效") from exc
    if len(dates) != len(set(dates)):
        raise ModelLifecycleError("净值序列包含重复交易日，拒绝重复计入观察期")
    if len(ordered) < MIN_NAV_OBSERVATIONS:
        raise ModelLifecycleError("灰度期有效净值交易日不足")
    try:
        raw_values = [item["nav"] for item in ordered]
        if any(isinstance(value, bool) for value in raw_values):
            raise ValueError("boolean NAV is not valid")
        values = [float(value) for value in raw_values]
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ModelLifecycleError("净值序列包含无效数值") from exc
    if any(not math.isfinite(value) or value <= 0 for value in values):
        raise ModelLifecycleError("净值序列包含非正数或非有限值")
    returns = [values[i] / values[i - 1] - 1.0 for i in range(1, len(values))]
    if not returns or any(not math.isfinite(value) for value in returns):
        raise ModelLifecycleError("净值收益序列无效")
    mean_return = sum(returns) / len(returns)
    variance = sum((value - mean_return) ** 2 for value in returns) / max(1, len(returns) - 1)
    deviation = math.sqrt(variance)
    sharpe = mean_return / deviation * math.sqrt(252) if deviation > 0 else 0.0
    peak = values[0]
    max_drawdown = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - value) / peak)
    if isinstance(closed_trades, bool) or not isinstance(closed_trades, int) or closed_trades < 0:
        raise ModelLifecycleError("灰度期平仓交易数无效")
    return {
        "net_return": values[-1] / values[0] - 1.0,
        "sharpe_ratio": sharpe,
        "max_drawdown": max_drawdown,
        "closed_trades": closed_trades,
        "observation_days": len(values),
    }



def _assert_no_unhandled_adjustment_event(session, *, code: str, start_date: date,
                                           end_date: date, source: str) -> list[tuple]:
    """Detect split/dividend adjustment-factor changes while a position is held."""
    expected_dates = session.execute(text("""
        SELECT trade_date FROM trade_calendar
        WHERE market='cn' AND is_open=1
          AND trade_date>=:start_date AND trade_date<=:end_date
        ORDER BY trade_date
    """), {"start_date": start_date, "end_date": end_date}).scalars().all()
    pairs = session.execute(text("""
        SELECT q.trade_date,q.close AS adjusted_close,n.close AS raw_close,
               q.quality_status AS adjusted_bar_status,
               n.quality_status AS raw_bar_status,
               nq.quality_status AS raw_audited_status
        FROM daily_bars q
        LEFT JOIN daily_bars n
          ON n.code=q.code AND n.trade_date=q.trade_date
         AND n.source=q.source AND n.adjust_type='none' AND n.quality_status='passed'
        LEFT JOIN data_quality nq
          ON nq.code=n.code AND nq.trade_date=n.trade_date
         AND nq.source=n.source AND nq.adjust_type='none'
        WHERE q.code=:code AND q.source=:source AND q.adjust_type='qfq'
          AND q.trade_date>=:start_date AND q.trade_date<=:end_date
        ORDER BY q.trade_date
    """), {"code": code, "source": source,
           "start_date": start_date, "end_date": end_date}).mappings().all()
    expected = [_as_date(day) for day in expected_dates]
    observed = [_as_date(row["trade_date"]) for row in pairs]
    if not expected or observed != expected:
        raise ModelLifecycleError(f"{code} 持仓期间复权因子交易日覆盖不完整")
    factors = []
    evidence = []
    for row in pairs:
        pair_date = _as_date(row["trade_date"])
        if row["raw_close"] is None:
            raise ModelLifecycleError(f"{code} 持仓期间缺少未复权行情，无法核验公司行动")
        if (row["adjusted_bar_status"] != "passed"
                or row["raw_bar_status"] != "passed"
                or row["raw_audited_status"] != "passed"):
            raise ModelLifecycleError(f"{code} 持仓期间复权/未复权行情质量未通过")
        adjusted = Decimal(str(row["adjusted_close"]))
        raw = Decimal(str(row["raw_close"]))
        if not adjusted.is_finite() or not raw.is_finite() or adjusted <= 0 or raw <= 0:
            raise ModelLifecycleError(f"{code} 复权因子输入无效")
        quality = session.execute(text("""
            SELECT quality_status FROM data_quality
            WHERE code=:code AND trade_date=:trade_date
              AND source=:source AND adjust_type='qfq'
        """), {"code": code, "trade_date": pair_date,
               "source": source}).scalars().all()
        if set(quality) != {"passed"}:
            raise ModelLifecycleError(f"{code} 持仓期间复权行情质量未通过")
        factors.append(adjusted / raw)
        evidence.append((
            pair_date.isoformat(), str(adjusted), str(raw),
            row["adjusted_bar_status"], row["raw_bar_status"],
            row["raw_audited_status"], tuple(sorted(quality)),
        ))
    if not factors:
        raise ModelLifecycleError(f"{code} 复权因子历史为空")
    baseline = factors[0]
    if any(abs(value - baseline) > Decimal("0.0001") for value in factors[1:]):
        raise ModelLifecycleError(f"{code} 持仓期间检测到未处理的公司行动调整")
    return evidence



def reconstruct_daily_nav(
    session, *, account_id: str, trade_date: date,
    source: str = "baostock", adjust_type: str = "none",
    limit_source: str | None = None,
    market_input_sha256: str | None = None,
    paired_comparison_run_id: int | None = None,
    paired_role: str | None = None,
    paired_model_version_id: int | None = None,
    commission_rate: Decimal = Decimal("0.0003"),
    min_commission: Decimal = Decimal("5"),
    stamp_duty_rate: Decimal = Decimal("0.0005"),
    transfer_fee_rate: Decimal = Decimal("0.00001"),
    slippage_rate: Decimal = Decimal("0.001"),
) -> dict:
    """Rebuild one day's cash/holdings and, when paired, bind shared market evidence."""
    limit_source = limit_source or source
    paired_context = (paired_comparison_run_id, paired_role, paired_model_version_id)
    fee_policy = (commission_rate, min_commission, stamp_duty_rate, transfer_fee_rate, slippage_rate)
    if any(isinstance(value, bool) for value in fee_policy):
        raise ModelLifecycleError("模拟交易费用参数无效")
    try:
        commission_rate, min_commission, stamp_duty_rate, transfer_fee_rate, slippage_rate = (
            Decimal(str(value)) for value in fee_policy
        )
    except Exception as exc:
        raise ModelLifecycleError("模拟交易费用参数无效") from exc
    if (any(not value.is_finite() or value < 0 or value > Decimal("0.1")
            for value in (commission_rate, stamp_duty_rate, transfer_fee_rate, slippage_rate))
            or not min_commission.is_finite() or min_commission < 0):
        raise ModelLifecycleError("模拟交易费用参数超出范围")
    if any(value is not None for value in paired_context):
        if (isinstance(paired_comparison_run_id, bool)
                or not isinstance(paired_comparison_run_id, int)
                or paired_comparison_run_id <= 0
                or paired_role not in {"candidate", "incumbent"}
                or isinstance(paired_model_version_id, bool)
                or not isinstance(paired_model_version_id, int)
                or paired_model_version_id <= 0):
            raise ModelLifecycleError("paired NAV 执行归因上下文无效")
        if (not isinstance(market_input_sha256, str) or len(market_input_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in market_input_sha256)):
            raise ModelLifecycleError("paired NAV 缺少共同市场输入 SHA-256")
    elif market_input_sha256 is not None:
        raise ModelLifecycleError("非 paired NAV 不接受 paired market fingerprint")
    if not isinstance(limit_source, str) or not limit_source.strip():
        raise ModelLifecycleError("模拟成交涨跌停数据源无效")
    account = session.execute(text("""
        SELECT id,status,initial_cash,cash_balance,last_execution_date
        FROM paper_accounts WHERE id=:account
    """), {"account": account_id}).mappings().one_or_none()
    if account is None or account["status"] != "active":
        raise ModelLifecycleError("灰度模拟账户不存在或已停用")
    cutoff = datetime.combine(trade_date, time.max)
    ledger = session.execute(text("""
        SELECT id,event_type,amount,balance_after,created_at,reference_id,idempotency_key
        FROM paper_ledger_entries
        WHERE account_id=:account AND created_at<=:cutoff
        ORDER BY created_at,id
    """), {"account": account_id, "cutoff": cutoff}).mappings().all()
    opening_entries = [
        row for row in ledger
        if row["event_type"] == "deposit"
        and row["idempotency_key"] == f"account-opening:{account_id}"
    ]
    initial_cash = Decimal(str(account["initial_cash"]))
    if (len(opening_entries) != 1
            or Decimal(str(opening_entries[0]["amount"])) != initial_cash
            or Decimal(str(opening_entries[0]["balance_after"])) != initial_cash):
        raise ModelLifecycleError("模拟账户开户现金账本与初始资金不一致")
    opening_entry_ids = {str(row["id"]) for row in opening_entries}
    external_cash_flow_count = sum(
        1 for row in ledger
        if row["event_type"] in {"deposit", "withdrawal"}
        and str(row["id"]) not in opening_entry_ids
    )
    if external_cash_flow_count:
        raise ModelLifecycleError("模拟账户存在非开户资金变动，净值核算失败关闭")
    cash_dividend_applications = session.execute(text("""
        SELECT id,event_id,code,record_date,payment_date,eligible_quantity,
               cash_per_share,gross_amount,tax_lots_initialized,document_sha256,contract_sha256
        FROM paper_cash_dividend_applications
        WHERE account_id=:account AND payment_date<=:trade_date AND applied_at<=:cutoff
        ORDER BY payment_date,event_id,id
    """), {"account": account_id, "trade_date": trade_date, "cutoff": cutoff}).mappings().all()
    cash_dividend_by_key = {
        f"cash-dividend:{row['id']}": row for row in cash_dividend_applications
    }
    ledger_by_key = {row["idempotency_key"]: row for row in ledger}
    for key, application in cash_dividend_by_key.items():
        entry = ledger_by_key.get(key)
        if (entry is None or entry["event_type"] != "corporate_action"
                or str(entry["reference_id"]) != str(application["id"])
                or Decimal(str(entry["amount"])).quantize(Decimal("0.0001"))
                   != Decimal(str(application["gross_amount"])).quantize(Decimal("0.0001"))
                or Decimal(str(application["gross_amount"])) <= 0
                or int(application["eligible_quantity"]) <= 0
                or Decimal(str(application["cash_per_share"])) <= 0
                or _as_date(application["payment_date"]) < _as_date(application["record_date"])):
            raise ModelLifecycleError("现金分红应用记录与现金账本不一致")
    dividend_tax_allocations = session.execute(text("""
        SELECT a.id,a.application_id,a.tax_lot_id,a.fill_id,a.sale_date,
               a.sold_quantity,a.tax_rate,a.tax_amount,a.created_at,
               l.acquisition_date,l.cash_per_share,l.account_id AS lot_account_id
        FROM paper_dividend_tax_allocations a
        JOIN paper_dividend_tax_lots l ON l.id=a.tax_lot_id
        WHERE a.account_id=:account AND a.sale_date<=:trade_date AND a.created_at<=:cutoff
        ORDER BY a.sale_date,a.created_at,a.id
    """), {"account": account_id, "trade_date": trade_date, "cutoff": cutoff}).mappings().all()
    dividend_tax_lot_totals = {
        str(row["application_id"]): int(row["lot_quantity"])
        for row in session.execute(text("""
            SELECT application_id,SUM(original_quantity) AS lot_quantity
            FROM paper_dividend_tax_lots
            WHERE account_id=:account AND created_at<=:cutoff
            GROUP BY application_id
        """), {"account": account_id, "cutoff": cutoff}).mappings().all()
    }
    dividend_tax_by_key = {
        f"cash-dividend-tax:{row['id']}": row for row in dividend_tax_allocations
        if Decimal(str(row["tax_amount"])) > 0
    }
    for key, allocation in dividend_tax_by_key.items():
        entry = ledger_by_key.get(key)
        expected_tax = (Decimal(str(allocation["cash_per_share"])) * int(allocation["sold_quantity"])
                        * Decimal(str(allocation["tax_rate"]))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if (entry is None or entry["event_type"] != "corporate_action"
                or str(entry["reference_id"]) != str(allocation["id"])
                or Decimal(str(entry["amount"])).quantize(Decimal("0.0001"))
                   != -Decimal(str(allocation["tax_amount"])).quantize(Decimal("0.0001"))
                or expected_tax != Decimal(str(allocation["tax_amount"])).quantize(Decimal("0.01"))
                or allocation["lot_account_id"] != account_id
                or allocation["sale_date"] <= _as_date(allocation["acquisition_date"])
                or not any(str(app["id"]) == str(allocation["application_id"])
                           and bool(app["tax_lots_initialized"])
                           for app in cash_dividend_applications)):
            raise ModelLifecycleError("现金分红 FIFO 税款分摊与税款账本不一致")
    if any(key.startswith("cash-dividend-tax:") and key not in dividend_tax_by_key
           for key in ledger_by_key):
        raise ModelLifecycleError("现金分红税款流水缺少对应 FIFO 分摊记录")
    rights_subscriptions = session.execute(text("""
        SELECT id,event_id,code,record_date,subscription_start_date,subscription_end_date,
               new_shares_listing_date,entitled_quantity,subscribed_quantity,unsubscribed_quantity,
               subscription_price,subscription_amount,
               CASE WHEN settled_at IS NOT NULL AND DATE(settled_at)<=:trade_date
                    THEN status ELSE 'pending_allotment' END AS status,
               CASE WHEN settled_at IS NOT NULL AND DATE(settled_at)<=:trade_date
                    THEN waived_quantity ELSE 0 END AS waived_quantity,
               CASE WHEN settled_at IS NOT NULL AND DATE(settled_at)<=:trade_date
                    THEN allotted_quantity ELSE NULL END AS allotted_quantity,
               CASE WHEN settled_at IS NOT NULL AND DATE(settled_at)<=:trade_date
                    THEN refund_amount ELSE NULL END AS refund_amount,
               CASE WHEN settled_at IS NOT NULL AND DATE(settled_at)<=:trade_date
                    THEN allotment_fact_id ELSE NULL END AS allotment_fact_id,
               CASE WHEN settled_at IS NOT NULL AND DATE(settled_at)<=:trade_date
                    THEN allotment_review_id ELSE NULL END AS allotment_review_id,
               CASE WHEN settled_at IS NOT NULL AND DATE(settled_at)<=:trade_date
                    THEN allotment_document_sha256 ELSE NULL END AS allotment_document_sha256,
               CASE WHEN settled_at IS NOT NULL AND DATE(settled_at)<=:trade_date
                    THEN settled_at ELSE NULL END AS settled_at,
               document_sha256,contract_sha256,created_at
        FROM paper_rights_issue_subscriptions
        WHERE account_id=:account AND DATE(created_at)<=:trade_date
        ORDER BY created_at,event_id,id
    """), {"account": account_id, "trade_date": trade_date}).mappings().all()
    rights_subscription_by_key = {
        f"rights-subscription:{row['id']}": row for row in rights_subscriptions
    }
    settled_rights = {
        row["id"]: row for row in rights_subscriptions
        if row["status"] != "pending_allotment" and row["settled_at"] is not None
        and _as_date(row["settled_at"]) <= trade_date
    }
    rights_refund_by_key = {
        f"rights-refund:{row['id']}": row for row in settled_rights.values()
        if Decimal(str(row["refund_amount"] or 0)) > 0
    }
    for key, application in rights_subscription_by_key.items():
        entry = ledger_by_key.get(key)
        if (entry is None or entry["event_type"] != "corporate_action"
                or str(entry["reference_id"]) != str(application["id"])
                or Decimal(str(entry["amount"])).quantize(Decimal("0.0001"))
                   != -Decimal(str(application["subscription_amount"])).quantize(Decimal("0.0001"))
                or int(application["subscribed_quantity"]) <= 0
                or int(application["entitled_quantity"]) != int(application["subscribed_quantity"]) + int(application["unsubscribed_quantity"])
                or (application["status"] == "pending_allotment" and application["allotted_quantity"] is not None)
                or (application["status"] != "pending_allotment" and (
                    application["allotted_quantity"] is None
                    or int(application["allotted_quantity"]) < 0
                    or int(application["allotted_quantity"]) > int(application["subscribed_quantity"])
                    or int(application["waived_quantity"]) != int(application["unsubscribed_quantity"])
                    or application["refund_amount"] is None
                    or Decimal(str(application["refund_amount"])).quantize(Decimal("0.0001"))
                       != (Decimal(str(application["subscription_amount"]))
                           - Decimal(str(application["subscription_price"])) * int(application["allotted_quantity"])).quantize(Decimal("0.0001"))
                ))):
            raise ModelLifecycleError("配股认购应用记录与现金账本不一致")
    cash_events = {"deposit", "withdrawal", "buy_fill", "sell_fill", "corporate_action"}
    non_cash_events = {"buy_reservation", "reservation_release"}
    supported_events = cash_events | non_cash_events
    supported_corporate_action_keys = (set(cash_dividend_by_key) | set(dividend_tax_by_key)
                                        | set(rights_subscription_by_key) | set(rights_refund_by_key))
    unsupported = [
        row["event_type"] for row in ledger
        if row["event_type"] not in supported_events
        or (row["event_type"] == "corporate_action"
            and row["idempotency_key"] not in supported_corporate_action_keys)
    ]
    if unsupported:
        raise ModelLifecycleError(
            "账户存在尚未支持的公司行动或账务调整，净值核算失败关闭"
        )
    if any(key.startswith("cash-dividend:") and key not in cash_dividend_by_key
           for key in ledger_by_key):
        raise ModelLifecycleError("现金分红账本流水缺少对应权益应用记录")
    if any(key.startswith("rights-subscription:") and key not in rights_subscription_by_key
           for key in ledger_by_key):
        raise ModelLifecycleError("配股认购账本流水缺少对应认购应用记录")
    if any(key.startswith("rights-refund:") and key not in rights_refund_by_key
           for key in ledger_by_key):
        raise ModelLifecycleError("配股退款账本流水缺少对应结算记录")
    for key, application in rights_refund_by_key.items():
        entry = ledger_by_key.get(key)
        if (entry is None or entry["event_type"] != "corporate_action"
                or str(entry["reference_id"]) != str(application["id"])
                or Decimal(str(entry["amount"])).quantize(Decimal("0.0001"))
                   != Decimal(str(application["refund_amount"])).quantize(Decimal("0.0001"))):
            raise ModelLifecycleError("配股退款应用记录与现金账本不一致")
    cash = sum((Decimal(str(row["amount"])) for row in ledger
                if row["event_type"] in cash_events), Decimal("0"))
    # Compare with a balance recorded at the latest ledger timestamp in
    # this cutoff. Several entries may share that timestamp, so UUID order is
    # deliberately ignored; an older matching balance must not mask a corrupt
    # final ledger group.
    if not ledger:
        raise ModelLifecycleError("历史日期缺少模拟账户现金账本")
    latest_ledger_at = max(row["created_at"] for row in ledger)
    latest_ledger_balances = {
        Decimal(str(row["balance_after"])).quantize(Decimal("0.0001"))
        for row in ledger if row["created_at"] == latest_ledger_at
    }
    if cash.quantize(Decimal("0.0001")) not in latest_ledger_balances:
        raise ModelLifecycleError("历史模拟账户现金账本余额不一致")
    if cash < 0:
        raise ModelLifecycleError("历史现金余额为负数，净值核算失败关闭")
    fills = [
        dict(row) for row in session.execute(text("""
            SELECT f.code,f.side,f.quantity,f.trade_date,f.order_id,f.id,
                   f.net_cash_change,f.price,f.gross_amount,f.commission,
                   f.stamp_duty,f.transfer_fee,f.slippage,f.market_snapshot_id,
                   o.account_id AS order_account_id,o.code AS order_code,
                   o.side AS order_side,o.quantity AS order_quantity,
                   o.filled_quantity AS order_filled_quantity,
                   CASE WHEN o.created_at IS NOT NULL
                              AND DATE(o.created_at) <= f.trade_date
                        THEN 1 ELSE 0 END AS order_date_valid
            FROM paper_fills f
            LEFT JOIN paper_orders o ON o.id=f.order_id
            WHERE f.account_id=:account AND f.trade_date<=:trade_date
            ORDER BY f.trade_date,f.created_at,f.id
        """), {"account": account_id, "trade_date": trade_date}).mappings().all()
    ]
    for fill in fills:
        fill["trade_date"] = _as_date(fill["trade_date"])
    for application in cash_dividend_applications:
        has_post_record_sale = any(
            fill["code"] == application["code"] and fill["side"] == "sell"
            and _as_date(fill["trade_date"]) > _as_date(application["record_date"])
            for fill in fills
        )
        lot_total_as_of_cutoff = dividend_tax_lot_totals.get(str(application["id"]), 0)
        if has_post_record_sale and lot_total_as_of_cutoff != int(application["eligible_quantity"]):
            raise ModelLifecycleError("历史现金分红税务批次在估值日尚未完整初始化，存在登记日后卖出，净值核算失败关闭")
        if (application["tax_lots_initialized"] and lot_total_as_of_cutoff
                and lot_total_as_of_cutoff != int(application["eligible_quantity"])):
            raise ModelLifecycleError("现金分红税务批次数量与登记日权益数量不一致")
    quantities: dict[str, int] = {}
    holding_start_dates: dict[str, date] = {}
    holding_intervals: dict[str, list[tuple[date, date]]] = {}
    closed_trades = 0
    expected_fill_ledger: dict[tuple[str, date, str], Decimal] = {}
    cumulative_order_fills: dict[str, int] = {}
    cumulative_order_gross: dict[str, Decimal] = {}
    cumulative_order_commission: dict[str, Decimal] = {}
    invalid_fee_count = 0
    rights_events = sorted(
        settled_rights.values(),
        key=lambda item: (_as_date(item["new_shares_listing_date"]), str(item["id"])),
    )
    applied_rights_ids: set[str] = set()
    for fill in fills:
        if isinstance(fill["trade_date"], str):
            fill_date = date.fromisoformat(fill["trade_date"][:10])
        elif isinstance(fill["trade_date"], datetime):
            fill_date = fill["trade_date"].date()
        else:
            fill_date = fill["trade_date"]
        code = str(fill["code"])
        for application in rights_events:
            application_id = str(application["id"])
            listing_date = _as_date(application["new_shares_listing_date"])
            if (application_id not in applied_rights_ids
                    and str(application["code"]) == code and listing_date <= fill_date):
                allotted = int(application["allotted_quantity"] or 0)
                if allotted < 0:
                    raise ModelLifecycleError("配股实际获配数量无效")
                prior_quantity = quantities.get(code, 0)
                quantities[code] = prior_quantity + allotted
                if prior_quantity == 0 and allotted:
                    holding_start_dates[code] = listing_date
                applied_rights_ids.add(application_id)
        event_type = "buy_fill" if fill["side"] == "buy" else "sell_fill"
        key = (str(fill["order_id"]), fill_date, event_type)
        current = quantities.get(code, 0)
        quantity = int(fill["quantity"])
        if quantity <= 0 or fill["side"] not in ("buy", "sell"):
            raise ModelLifecycleError("模拟成交记录无效")
        order_id = str(fill["order_id"])
        if (fill["order_date_valid"] != 1):
            raise ModelLifecycleError("模拟成交日期早于所属订单创建时间")
        if (fill["order_account_id"] != account_id
                or fill["order_code"] != code
                or fill["order_side"] != fill["side"]
                or fill["order_quantity"] is None
                or fill["order_filled_quantity"] is None):
            raise ModelLifecycleError("模拟成交与所属订单账户、股票或方向不匹配")
        cumulative_order_fills[order_id] = (
            cumulative_order_fills.get(order_id, 0) + quantity
        )
        if (cumulative_order_fills[order_id] > int(fill["order_quantity"])
                or cumulative_order_fills[order_id] > int(fill["order_filled_quantity"])):
            raise ModelLifecycleError("模拟成交累计数量超过订单数量或已成交数量")
        expected_snapshot_id = (
            f"{code}:{fill_date.isoformat()}:{source}:{limit_source}"
        )
        if fill["market_snapshot_id"] != expected_snapshot_id:
            raise ModelLifecycleError("模拟成交行情或涨跌停数据源与候选灰度配置不一致")
        price = Decimal(str(fill["price"]))
        gross_amount = Decimal(str(fill["gross_amount"]))
        commission = Decimal(str(fill["commission"]))
        stamp_duty = Decimal(str(fill["stamp_duty"]))
        transfer_fee = Decimal(str(fill["transfer_fee"]))
        slippage = Decimal(str(fill["slippage"]))
        net_cash_change = Decimal(str(fill["net_cash_change"]))
        if (price <= 0 or gross_amount <= 0
                or abs(gross_amount - price * quantity) > Decimal("0.0001")
                or min(commission, stamp_duty, transfer_fee, slippage) < 0):
            raise ModelLifecycleError("模拟成交价格、金额或费用明细无效")
        total_cost = commission + stamp_duty + transfer_fee + slippage
        expected_cash_change = (
            -(gross_amount + total_cost) if fill["side"] == "buy"
            else gross_amount - total_cost
        )
        if abs(net_cash_change - expected_cash_change) > Decimal("0.0001"):
            raise ModelLifecycleError("模拟成交净现金变动与费用明细不一致")
        money = lambda value: Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        cumulative_gross = cumulative_order_gross.get(order_id, Decimal("0")) + gross_amount
        prior_commission = cumulative_order_commission.get(order_id, Decimal("0"))
        expected_total_commission = max(cumulative_gross * commission_rate, min_commission)
        expected_commission = money(max(Decimal("0"), expected_total_commission - prior_commission))
        expected_stamp_duty = money(gross_amount * stamp_duty_rate) if fill["side"] == "sell" else Decimal("0")
        expected_transfer_fee = money(gross_amount * transfer_fee_rate)
        expected_slippage = money(gross_amount * slippage_rate)
        if any(abs(actual - expected) > Decimal("0.0001") for actual, expected in (
            (commission, expected_commission), (stamp_duty, expected_stamp_duty),
            (transfer_fee, expected_transfer_fee), (slippage, expected_slippage),
        )):
            invalid_fee_count += 1
        cumulative_order_gross[order_id] = cumulative_gross
        cumulative_order_commission[order_id] = prior_commission + commission
        expected_fill_ledger[key] = expected_fill_ledger.get(key, Decimal("0")) + net_cash_change
        next_quantity = current + quantity if fill["side"] == "buy" else current - quantity
        if next_quantity < 0:
            raise ModelLifecycleError("历史成交重建出负持仓，净值核算失败关闭")
        if current == 0 and next_quantity > 0:
            holding_start_dates[code] = fill_date
        if fill["side"] == "sell" and next_quantity == 0 and current > 0:
            closed_trades += 1
            holding_start = holding_start_dates.pop(code, None)
            if holding_start is not None:
                holding_intervals.setdefault(code, []).append((holding_start, fill_date))
        quantities[code] = next_quantity
    corporate_applications = session.execute(text("""
        SELECT id,event_id,code,record_date,effective_date,record_date_quantity,
               entitlement_quantity,shares_per_10,document_sha256,contract_sha256
        FROM paper_corporate_action_applications
        WHERE account_id=:account AND effective_date<=:trade_date
        ORDER BY effective_date,event_id,id
    """), {"account": account_id, "trade_date": trade_date}).mappings().all()
    for application in corporate_applications:
        entitlement = int(application["entitlement_quantity"])
        if (entitlement <= 0 or int(application["record_date_quantity"]) <= 0
                or application["effective_date"] < application["record_date"]):
            raise ModelLifecycleError("公司行为权益入账记录无效")
        quantities[str(application["code"])] = (
            quantities.get(str(application["code"]), 0) + entitlement
        )

    for application in rights_events:
        application_id = str(application["id"])
        listing_date = _as_date(application["new_shares_listing_date"])
        if application_id not in applied_rights_ids and listing_date <= trade_date:
            allotted = int(application["allotted_quantity"] or 0)
            if allotted < 0:
                raise ModelLifecycleError("配股实际获配数量无效")
            code = str(application["code"])
            prior_quantity = quantities.get(code, 0)
            quantities[code] = prior_quantity + allotted
            if prior_quantity == 0 and allotted:
                holding_start_dates[code] = listing_date
            applied_rights_ids.add(application_id)
    actual_fill_ledger: dict[tuple[str, date, str], list[Decimal]] = {}
    for entry in ledger:
        if entry["event_type"] in ("buy_fill", "sell_fill"):
            event_date = _as_date(entry["created_at"])
            key = (str(entry["reference_id"]), event_date, entry["event_type"])
            actual_fill_ledger.setdefault(key, []).append(Decimal(str(entry["amount"])))
    if set(actual_fill_ledger) != set(expected_fill_ledger):
        raise ModelLifecycleError("模拟成交与现金账本流水不匹配")
    for key, expected_amount in expected_fill_ledger.items():
        actual_amounts = actual_fill_ledger[key]
        if len(actual_amounts) != 1 or actual_amounts[0].quantize(Decimal("0.0001")) != expected_amount.quantize(Decimal("0.0001")):
            raise ModelLifecycleError("模拟成交金额与现金账本金额不一致")
    held = {code: qty for code, qty in quantities.items() if qty > 0}
    last_execution_date = (
        _as_date(account["last_execution_date"])
        if account["last_execution_date"] is not None else None
    )
    if last_execution_date is None or last_execution_date <= trade_date:
        persisted_positions = session.execute(text("""
            SELECT code,quantity FROM paper_positions
            WHERE account_id=:account AND quantity>0
        """), {"account": account_id}).mappings().all()
        persisted = {str(row["code"]): int(row["quantity"]) for row in persisted_positions}
        if persisted != held:
            raise ModelLifecycleError("模拟持仓表与成交账本重建结果不一致")
    if invalid_fee_count and paired_comparison_run_id is None:
        raise ModelLifecycleError("模拟成交费用与执行费用策略不一致")
    unattributed_order_count = 0
    execution_complete = True
    if paired_comparison_run_id is not None:
        client_prefix = (
            f"paired-{paired_comparison_run_id}-{paired_role}-"
            f"{paired_model_version_id}-%"
        )
        reason_prefix = (
            f"stock-pool-pair:{paired_comparison_run_id}:{paired_role}:"
            f"{paired_model_version_id};%"
        )
        unattributed_order_count = int(session.execute(text("""
            SELECT COUNT(*) FROM paper_orders
            WHERE account_id=:account AND created_at<=:cutoff
              AND (client_order_id NOT LIKE :client_prefix
                   OR reason NOT LIKE :reason_prefix)
        """), {
            "account": account_id, "cutoff": cutoff,
            "client_prefix": client_prefix, "reason_prefix": reason_prefix,
        }).scalar_one() or 0)
        active_orders = int(session.execute(text("""
            SELECT COUNT(*) FROM paper_orders
            WHERE account_id=:account AND created_at<=:cutoff
              AND status IN ('pending','partially_filled')
        """), {"account": account_id, "cutoff": cutoff}).scalar_one() or 0)
        execution_complete = active_orders == 0
    market_value = Decimal("0")
    price_evidence = []
    for code, quantity in quantities.items():
        if quantity > 0:
            holding_start = holding_start_dates.get(code)
            if holding_start is None:
                raise ModelLifecycleError("历史持仓缺少可核验的建仓日期")
            holding_intervals.setdefault(code, []).append((holding_start, trade_date))
    # Validate source quality and corporate-action continuity for every actual
    # holding interval, including positions already closed before this NAV date.
    historical_price_evidence = []
    for code, intervals in sorted(holding_intervals.items()):
        for interval_start, interval_end in intervals:
            historical_price_evidence.append((
                code, interval_start.isoformat(), interval_end.isoformat(),
                _assert_no_unhandled_adjustment_event(
                    session, code=code, start_date=interval_start,
                    end_date=interval_end, source=source,
                ),
            ))
    for code, quantity in sorted(held.items()):
        rows = session.execute(text("""
            SELECT b.close,b.quality_status,q.quality_status AS audited_status,
                   b.source,b.adjust_type,b.trade_date
            FROM daily_bars b
            JOIN data_quality q
              ON q.code=b.code AND q.trade_date=b.trade_date
             AND q.source=b.source AND q.adjust_type=b.adjust_type
            WHERE b.code=:code AND b.trade_date=:trade_date
              AND b.source=:source AND b.adjust_type=:adjust_type
        """), {"code": code, "trade_date": trade_date,
               "source": source, "adjust_type": adjust_type}).mappings().all()
        if (len(rows) != 1 or rows[0]["quality_status"] != "passed"
                or rows[0]["audited_status"] != "passed"):
            raise ModelLifecycleError(f"{code} 在 {trade_date} 缺少唯一且质量审核通过的收盘价")
        close = Decimal(str(rows[0]["close"]))
        if not close.is_finite() or close <= 0:
            raise ModelLifecycleError(f"{code} 在 {trade_date} 的收盘价无效")
        market_value += close * quantity
        price_evidence.append((code, quantity, str(close), rows[0]["source"], rows[0]["adjust_type"]))
    nav = cash + market_value
    if not nav.is_finite() or nav <= 0:
        raise ModelLifecycleError("模拟账户净值不是正数")
    input_evidence = {
        "account_id": account_id,
        "trade_date": trade_date.isoformat(),
        "source": source,
        "adjust_type": adjust_type,
        "limit_source": limit_source,
        "prices": price_evidence,
        "historical_price_quality": historical_price_evidence,
    }
    ledger_evidence = {
        "account_id": account_id,
        "trade_date": trade_date.isoformat(),
        "corporate_action_applications": [
            (str(row["id"]), str(row["event_id"]), str(row["code"]),
             _as_date(row["record_date"]).isoformat(), _as_date(row["effective_date"]).isoformat(),
             int(row["record_date_quantity"]), int(row["entitlement_quantity"]),
             str(row["shares_per_10"]), str(row["document_sha256"]),
             str(row["contract_sha256"]))
            for row in corporate_applications
        ],
        "cash_dividend_tax_allocations": [
            (str(row["id"]), str(row["application_id"]), str(row["tax_lot_id"]),
             str(row["fill_id"]), _as_date(row["sale_date"]).isoformat(),
             int(row["sold_quantity"]), str(row["tax_rate"]), str(row["tax_amount"]),
             _as_date(row["acquisition_date"]).isoformat(), str(row["cash_per_share"]))
            for row in dividend_tax_allocations
        ],
        "cash_dividend_applications": [
            (str(row["id"]), str(row["event_id"]), str(row["code"]),
             _as_date(row["record_date"]).isoformat(), _as_date(row["payment_date"]).isoformat(),
             int(row["eligible_quantity"]), str(row["cash_per_share"]),
             str(row["gross_amount"]), bool(row["tax_lots_initialized"]),
             str(row["document_sha256"]), str(row["contract_sha256"]))
            for row in cash_dividend_applications
        ],
        "rights_issue_subscriptions": [
            (str(row["id"]), str(row["event_id"]), str(row["code"]),
             _as_date(row["record_date"]).isoformat(),
             _as_date(row["subscription_start_date"]).isoformat(),
             _as_date(row["subscription_end_date"]).isoformat(),
             _as_date(row["new_shares_listing_date"]).isoformat(),
             int(row["entitled_quantity"]), int(row["subscribed_quantity"]),
             int(row["unsubscribed_quantity"]), str(row["subscription_price"]),
             str(row["subscription_amount"]), row["status"],
              int(row["waived_quantity"]), row["allotted_quantity"],
              str(row["refund_amount"]) if row["refund_amount"] is not None else None,
              row["allotment_fact_id"], row["allotment_review_id"],
              row["allotment_document_sha256"],
              _as_date(row["settled_at"]).isoformat() if row["settled_at"] is not None else None,
             str(row["document_sha256"]), str(row["contract_sha256"]))
            for row in rights_subscriptions
        ],
        "fills": [
            (str(row["id"]), str(row["order_id"]), str(row["code"]),
             row["side"], int(row["quantity"]), row["trade_date"].isoformat(),
             str(row["price"]), str(row["gross_amount"]),
             str(row["commission"]), str(row["stamp_duty"]),
             str(row["transfer_fee"]), str(row["slippage"]),
             str(row["net_cash_change"]), str(row["market_snapshot_id"]))
            for row in fills
        ],
        "ledger": [
            (str(row["id"]), row["event_type"], str(row["amount"]),
             str(row["balance_after"]),
             (row["created_at"].isoformat() if hasattr(row["created_at"], "isoformat") else str(row["created_at"])),
             str(row["reference_id"]) if row["reference_id"] is not None else None,
             row["idempotency_key"])
            for row in ledger
        ],
    }
    evidence = {
        **input_evidence,
        "cash": str(cash),
        "market_value": str(market_value),
        **ledger_evidence,
    }
    def _sha256(payload):
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("utf-8")).hexdigest()
    fingerprint = _sha256(evidence)
    return {
        "trade_date": trade_date,
        "cash": cash,
        "market_value": market_value,
        "nav": nav,
        "account_id": account_id,
        "trade_date": trade_date,
        "initial_cash": initial_cash,
        "closed_trades": closed_trades,
        "input_sha256": _sha256(input_evidence),
        "market_input_sha256": market_input_sha256,
        "ledger_sha256": _sha256(ledger_evidence),
        "data_quality_passed": True,
        "ledger_reconciled": True,
        "execution_complete": execution_complete,
        "external_cash_flow_count": external_cash_flow_count,
        "unattributed_order_count": unattributed_order_count,
        "invalid_fee_count": invalid_fee_count,
        "fingerprint": fingerprint,
    }


def persist_rollout_nav(session, *, owner_id: str, pool_id: str, horizon_days: int,
                        candidate_version_id: int, account_id: str, trade_date: date,
                        source: str = "baostock",
                        adjust_type: str = "none") -> dict:
    binding = session.execute(text("""
        SELECT account_id FROM ml_stock_pool_rollout_accounts
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
          AND candidate_version_id=:candidate
    """), {"owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
           "candidate": candidate_version_id}).scalar_one_or_none()
    if binding != account_id:
        raise ModelLifecycleError("净值账户与候选版本绑定关系不匹配")
    result = reconstruct_daily_nav(
        session, account_id=account_id, trade_date=trade_date,
        source=source, adjust_type=adjust_type,
    )
    existing = session.execute(text("""
        SELECT account_id,source,adjust_type,input_sha256,
               cash_balance,market_value,nav
        FROM ml_stock_pool_rollout_nav_snapshots
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
          AND candidate_version_id=:candidate AND trade_date=:trade_date
        FOR UPDATE
    """), {"owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
           "candidate": candidate_version_id, "trade_date": trade_date}).mappings().one_or_none()
    if existing is not None:
        if (existing["account_id"] != account_id or existing["source"] != source
                or existing["adjust_type"] != adjust_type
                or existing["input_sha256"] != result["fingerprint"]
                or Decimal(str(existing["cash_balance"])).quantize(Decimal("0.0001")) != result["cash"].quantize(Decimal("0.0001"))
                or Decimal(str(existing["market_value"])).quantize(Decimal("0.0001")) != result["market_value"].quantize(Decimal("0.0001"))
                or Decimal(str(existing["nav"])).quantize(Decimal("0.0001")) != result["nav"].quantize(Decimal("0.0001"))):
            raise ModelLifecycleError("已存在的净值快照与重新核算证据不一致")
        return result
    session.execute(text("""
        INSERT INTO ml_stock_pool_rollout_nav_snapshots
          (owner_id,pool_id,horizon_days,candidate_version_id,account_id,trade_date,
           cash_balance,market_value,nav,source,adjust_type,input_sha256)
        VALUES (:owner,:pool,:horizon,:candidate,:account,:trade_date,:cash,
                :market_value,:nav,:source,:adjust_type,:fingerprint)
    """), {"owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
           "candidate": candidate_version_id, "account": account_id,
           "trade_date": trade_date, "cash": result["cash"], "market_value": result["market_value"],
           "nav": result["nav"], "source": source, "adjust_type": adjust_type,
           "fingerprint": result["fingerprint"]})
    return result


def load_rollout_nav_metrics(session, *, owner_id: str, pool_id: str,
                             horizon_days: int, candidate_version_id: int,
                             start_date: date | None = None) -> dict:
    rows = session.execute(text("""
        SELECT trade_date,nav FROM ml_stock_pool_rollout_nav_snapshots
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
          AND candidate_version_id=:candidate
          AND (:start_date IS NULL OR trade_date>=:start_date)
        ORDER BY trade_date
    """), {"owner": str(owner_id), "pool": pool_id,
           "horizon": horizon_days, "candidate": candidate_version_id,
           "start_date": start_date}).mappings().all()
    account_id = session.execute(text("""
        SELECT account_id FROM ml_stock_pool_rollout_accounts
        WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
          AND candidate_version_id=:candidate
    """), {"owner": str(owner_id), "pool": pool_id,
           "horizon": horizon_days, "candidate": candidate_version_id}).scalar_one_or_none()
    if account_id is None:
        raise ModelLifecycleError("灰度模拟账户尚未绑定")
    latest_nav_date = max(
        (_as_date(row["trade_date"]) for row in rows),
        default=None,
    )
    fills = []
    if latest_nav_date is not None:
        fills = [
            dict(row) for row in session.execute(text("""
                SELECT code,side,quantity,trade_date FROM paper_fills
                WHERE account_id=:account AND trade_date<=:latest_nav_date
                ORDER BY trade_date,created_at,id
            """), {"account": account_id,
                   "latest_nav_date": latest_nav_date}).mappings().all()
        ]
    quantities: dict[str, int] = {}
    closed_trades = 0
    for fill in fills:
        code = str(fill["code"])
        current = quantities.get(code, 0)
        quantity = int(fill["quantity"])
        if quantity <= 0 or fill["side"] not in {"buy", "sell"}:
            raise ModelLifecycleError("灰度成交记录无效")
        next_quantity = current + quantity if fill["side"] == "buy" else current - quantity
        if next_quantity < 0:
            raise ModelLifecycleError("灰度成交重建出负持仓")
        if (fill["side"] == "sell" and current > 0 and next_quantity == 0
                and (start_date is None or _as_date(fill["trade_date"]) >= start_date)):
            closed_trades += 1
        quantities[code] = next_quantity
    return calculate_nav_metrics(rows, closed_trades=closed_trades)
