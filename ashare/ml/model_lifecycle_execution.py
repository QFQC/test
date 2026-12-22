"""Automated paper-only execution for model shadow candidates."""
from __future__ import annotations

import hashlib
import json
import os
from decimal import Decimal, ROUND_FLOOR

from sqlalchemy import bindparam, text

from ashare.database import SessionLocal, now_shanghai_naive
from ashare.ml.model_lifecycle import ModelLifecycleError


def _paired_market_snapshot_sha256(
    history, *, stock_pool, trade_date, source: str, adjust_type: str,
    limit_source: str, raw_prices, price_limits=(),
) -> str:
    """Fingerprint the common, quality-approved market snapshot used by both models."""
    import pandas as pd

    pool_codes = sorted(set(stock_pool))
    if not pool_codes or len(pool_codes) != len(stock_pool):
        raise ModelLifecycleError("paired market fingerprint 股票池为空或包含重复证券")
    if not isinstance(source, str) or not source.strip() or adjust_type not in {"qfq", "hfq", "none"}:
        raise ModelLifecycleError("paired market fingerprint 行情源或复权口径无效")
    if not isinstance(limit_source, str) or not limit_source.strip():
        raise ModelLifecycleError("paired market fingerprint 涨跌停数据源无效")
    if not hasattr(history, "columns") or not {"code", "trade_date"}.issubset(history.columns):
        raise ModelLifecycleError("paired market fingerprint 缺少股票代码或交易日期")
    frame = history.copy()
    frame["code"] = frame["code"].astype(str)
    dates = pd.to_datetime(frame["trade_date"], errors="coerce")
    if dates.isna().any() or any(value.date() > trade_date for value in dates):
        raise ModelLifecycleError("paired market fingerprint 含无效或未来行情日期")
    frame["trade_date"] = dates.dt.strftime("%Y-%m-%d")
    if frame.duplicated(["code", "trade_date"]).any():
        raise ModelLifecycleError("paired market fingerprint 行情存在重复证券/日期")
    if set(frame["code"]) != set(pool_codes):
        raise ModelLifecycleError("paired market fingerprint 行情覆盖与股票池不一致")
    latest_date = trade_date.isoformat()
    latest_codes = set(frame.loc[frame["trade_date"] == latest_date, "code"])
    if latest_codes != set(pool_codes):
        raise ModelLifecycleError("paired market fingerprint 缺少股票池当日共同行情")
    frame = frame.sort_values(["code", "trade_date"], kind="mergesort")
    history_json = frame.to_json(
        orient="records", date_format="iso", double_precision=15,
    )
    prices = {}
    for code in pool_codes:
        try:
            price = Decimal(str(raw_prices[code]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ModelLifecycleError("paired market fingerprint 缺少股票池未复权收盘价") from exc
        if not price.is_finite() or price <= 0:
            raise ModelLifecycleError("paired market fingerprint 股票池收盘价无效")
        prices[code] = str(price)
    normalized_limits = []
    seen_limit_codes = set()
    for row in price_limits:
        code = str(row["code"])
        if (code not in pool_codes or code in seen_limit_codes
                or row["source"] != limit_source or row["trade_date"] != trade_date
                or row["security_status"] not in {"active", "suspended", "delisted", "unknown", "no_limit"}):
            raise ModelLifecycleError("paired market fingerprint 涨跌停行情归属或状态无效")
        if row["security_status"] == "no_limit":
            if row["upper_limit"] is not None or row["lower_limit"] is not None:
                raise ModelLifecycleError("paired market fingerprint 无涨跌停证券的价格字段必须为空")
            upper = lower = None
        else:
            upper = Decimal(str(row["upper_limit"]))
            lower = Decimal(str(row["lower_limit"]))
            if not upper.is_finite() or not lower.is_finite() or upper <= 0 or lower <= 0 or upper < lower:
                raise ModelLifecycleError("paired market fingerprint 涨跌停价格无效")
            upper, lower = str(upper), str(lower)
        normalized_limits.append((code, upper, lower, row["security_status"]))
        seen_limit_codes.add(code)
    if seen_limit_codes != set(pool_codes):
        raise ModelLifecycleError("paired market fingerprint 涨跌停数据未完整覆盖股票池")
    normalized_limits.sort()
    payload = {
        "contract": "stock1-paired-market-input-v1",
        "trade_date": trade_date.isoformat(),
        "stock_pool": pool_codes,
        "source": source,
        "adjust_type": adjust_type,
        "nav_adjust_type": "none",
        "limit_source": limit_source,
        "history_json": history_json,
        "unadjusted_pool_closes": prices,
        "price_limits": normalized_limits,
    }
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _build_daily_serving_model(model: dict, history, *, owner_id: str,
                                pool_id: str, horizon_days: int,
                                as_of_date, source: str,
                                adjust_type: str):
    """Refit on the same point-in-time rolling window used by walk-forward."""
    from ashare.ml.stock_pool_pipeline import (
        rolling_training_history,
        stock_pool_pipeline_fingerprint,
        train_stock_pool_model,
    )

    minimum_samples = model.get("minimum_samples", 1000)
    if (isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int)
            or not 100 <= minimum_samples <= 2_000_000):
        raise ModelLifecycleError("候选模型 minimum_samples 参数无效")
    expected_fingerprint = stock_pool_pipeline_fingerprint(
        horizon=horizon_days,
        minimum_samples=minimum_samples,
        data_source=source,
        adjust_type=adjust_type,
    )
    if (model.get("pipeline_fingerprint") != expected_fingerprint
            or str(model.get("owner_id")) != str(owner_id)
            or model.get("stock_pool_id") != pool_id
            or model.get("horizon") != horizon_days
            or model.get("data_source", "baostock") != source
            or model.get("adjust_type", "qfq") != adjust_type):
        raise ModelLifecycleError("候选模型工件身份或训练流水线与灰度范围不一致")
    policy = model.get("training_policy")
    expected_policy = {
        "frequency": "daily",
        "window_calendar_days": 240,
        "as_of_cutoff": "signal_date_inclusive",
        "future_rows": "forbidden",
        "fundamental_source": "baostock_financial",
        "fundamental_announcement_join": "strictly_before_signal_date",
        "fundamental_missing_values": "zero_after_point_in_time_join",
    }
    if policy != expected_policy:
        raise ModelLifecycleError("候选模型训练窗口策略与 Walk-forward 契约不一致")
    serving_history = rolling_training_history(history, as_of_date)
    if serving_history.empty:
        raise ModelLifecycleError("候选模型每日滚动训练窗口数据不足")
    # The stored immutable artifact is the versioned pipeline/universe contract
    # and OOS proof. Fitted weights are rebuilt point-in-time exactly as the
    # walk-forward strategy does for each signal date.
    serving_model = train_stock_pool_model(
        serving_history, model["stock_pool"], horizon=horizon_days,
        minimum_samples=minimum_samples, owner_id=owner_id,
    )
    if (serving_model.get("pipeline_fingerprint") != expected_fingerprint
            or serving_model.get("stock_pool_id") != pool_id):
        raise ModelLifecycleError("每日推理训练结果与候选模型契约不一致")
    return serving_model

def build_rollout_order_plan(*, recommendations, positions, prices,
                             equity, available_cash, top_n: int) -> list[dict]:
    """Build deterministic, lot-sized rebalance orders from verified close prices."""
    if isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 100:
        raise ModelLifecycleError("候选模型 top_n 参数无效")
    equity = Decimal(str(equity))
    cash = Decimal(str(available_cash))
    if not equity.is_finite() or equity <= 0 or not cash.is_finite() or cash < 0:
        raise ModelLifecycleError("模拟账户净值或可用现金无效")
    selected = []
    for item in recommendations:
        code = str(item.get("code", ""))
        if code and code not in selected:
            selected.append(code)
    selected = selected[:top_n]
    selected_set = set(selected)
    current = {str(item["code"]): item for item in positions}
    price_map = {str(code): Decimal(str(value)) for code, value in prices.items()}
    for code in set(current) | selected_set:
        price = price_map.get(code)
        if price is None or not price.is_finite() or price <= 0:
            raise ModelLifecycleError(f"{code} 缺少质量审核通过的未复权收盘价")
    plan = []
    for code, position in sorted(current.items()):
        if code in selected_set:
            continue
        quantity = int(position.get("sellable_quantity", 0))
        if quantity > 0:
            plan.append({"code": code, "side": "sell", "quantity": quantity,
                         "limit_price": price_map[code]})
    # Cap any one name at 20% even when walk-forward selects top_n=1.
    target_weight = min(Decimal("0.20"), Decimal("0.95") / Decimal(top_n))
    target_value = equity * target_weight
    for code in selected:
        position = current.get(code, {})
        held = int(position.get("quantity", 0))
        target_quantity = int(
            (target_value / price_map[code] / Decimal("100")).to_integral_value(
                rounding=ROUND_FLOOR
            )
        ) * 100
        if held > target_quantity:
            excess = ((held - target_quantity) // 100) * 100
            sell_quantity = min(excess, int(position.get("sellable_quantity", 0)))
            sell_quantity = (sell_quantity // 100) * 100
            if sell_quantity > 0:
                plan.append({"code": code, "side": "sell", "quantity": sell_quantity,
                             "limit_price": price_map[code]})
            continue
        delta = max(0, target_quantity - held)
        if delta <= 0:
            continue
        lots = min(delta // 100, int((cash / (price_map[code] * Decimal("100"))).to_integral_value(
            rounding=ROUND_FLOOR
        )))
        while lots > 0:
            gross = price_map[code] * Decimal(lots * 100)
            commission = max(gross * Decimal("0.0003"), Decimal("5"))
            transfer = gross * Decimal("0.00001")
            slippage = gross * Decimal("0.001")
            estimated_cost = gross + commission + transfer + slippage
            if estimated_cost <= cash:
                break
            lots -= 1
        quantity = lots * 100
        if quantity <= 0:
            continue
        plan.append({"code": code, "side": "buy", "quantity": quantity,
                     "limit_price": price_map[code]})
        cash -= estimated_cost
    return plan


def _record_rollout_failure(results: dict, rollout: dict, error: Exception) -> None:
    """Record a candidate-local failure without aborting other account rollouts."""
    results["failed"] += 1
    if len(results["failures"]) < 100:
        results["failures"].append({
            "owner_id": str(rollout.get("owner_id", "")),
            "pool_id": str(rollout.get("pool_id", "")),
            "candidate_version_id": rollout.get("candidate_version_id"),
            "reason": str(error)[:500],
        })


def _rollback_failed_rollout(*, owner_id: str, pool_id: str, horizon_days: int,
                            candidate_version_id: int | None, account_id: str | None,
                            reason: str, rollout_state: str = "shadow",
                            expected_previous_version_id: int | None = None) -> dict:
    """Fail closed and cancel unfilled orders after a candidate/champion execution error."""
    from ashare.ml.model_lifecycle import rollback_champion

    with SessionLocal() as session, session.begin():
        if candidate_version_id is None:
            from sqlalchemy import text
            state = session.execute(text("""
                SELECT candidate_version_id,rollout_state
                FROM ml_stock_pool_model_lifecycle
                WHERE owner_id=:owner AND pool_id=:pool AND horizon_days=:horizon
                FOR UPDATE
            """), {
                "owner": str(owner_id), "pool": pool_id, "horizon": horizon_days,
            }).mappings().one_or_none()
            if (state is None or state["rollout_state"] != "shadow"
                    or state["candidate_version_id"] is not None):
                return {"rolled_back": False, "cancelled": 0, "cancellation_failures": 0}
            rollback = rollback_champion(
                session, owner_id=owner_id, pool_id=pool_id,
                horizon_days=horizon_days, reason=reason[:1000],
                idempotency_key=f"execution-failed:missing-candidate:{pool_id}:{horizon_days}",
            )
        else:
            rollback = rollback_champion(
                session, owner_id=owner_id, pool_id=pool_id,
                horizon_days=horizon_days,
                reason=reason[:1000],
                idempotency_key=f"execution-failed:{candidate_version_id}",
                **(
                    {"expected_champion_version_id": candidate_version_id,
                     "expected_previous_version_id": expected_previous_version_id}
                    if rollout_state == "active"
                    else {"expected_candidate_version_id": candidate_version_id}
                ),
            )
    if rollback.get("stale"):
        return {"rolled_back": False, "cancelled": 0, "cancellation_failures": 0}

    from ashare.ml.model_lifecycle_monitor import _cancel_candidate_pending_orders
    cancellation = _cancel_candidate_pending_orders(
        account_id=account_id, candidate_version_id=candidate_version_id,
    )
    return {
        "rolled_back": True,
        "cancelled": int(cancellation.get("cancelled", 0)),
        "cancellation_failures": int(cancellation.get("failed", 0)),
    }




def _paired_account_orders_have_limits(
    *, account_id: str, trade_date, limit_source: str,
) -> bool:
    """Preflight order price-limit coverage before either paired account mutates."""
    with SessionLocal() as session:
        active_orders = session.execute(text("""
            SELECT DISTINCT code FROM paper_orders
            WHERE account_id=:account AND status IN ('pending','partially_filled')
        """), {"account": account_id}).scalars().all()
        if not active_orders:
            return True
        limit_statement = text("""
            SELECT COUNT(DISTINCT code) FROM daily_price_limits
            WHERE code IN :codes AND trade_date=:trade_date AND source=:source
        """).bindparams(bindparam("codes", expanding=True))
        available_limits = session.execute(
            limit_statement, {"codes": list(active_orders),
                              "trade_date": trade_date, "source": limit_source}
        ).scalar_one()
    return int(available_limits or 0) == len(set(active_orders))




def _paired_order_batch_ready(
    *, comparison_run_id: int, candidate_account_id: str, incumbent_account_id: str,
    trade_date,
) -> bool:
    """Recover incomplete paired staging before either account can execute."""
    from datetime import date
    from ashare.ml.model_lifecycle_comparison import (
        finalize_paired_order_batch, fail_paired_order_batch, paired_order_plan_sha256,
    )

    if type(trade_date) is not date:
        raise ModelLifecycleError("paired batch 当前执行日期必须是纯 date")

    # A staged batch is executable only on its exact intended trading date.
    # If market data has advanced beyond that date, its paired execution window
    # has been missed and the comparison must fail closed rather than process
    # one side on a later date. If data has not reached the batch date yet,
    # defer without changing either account.
    stale_staged_batch = False
    with SessionLocal() as gate_session:
        gate_run = gate_session.execute(text("""
            SELECT status,order_batch_trade_date,order_batch_status
            FROM ml_stock_pool_paired_comparison_runs
            WHERE id=:run FOR UPDATE
        """), {"run": comparison_run_id}).mappings().one_or_none()
        if gate_run is None or gate_run["status"] not in {"preparing", "running"}:
            return False
        gate_status = gate_run["order_batch_status"] or "none"
        if gate_status == "staged":
            batch_date = gate_run["order_batch_trade_date"]
            if batch_date is None:
                raise ModelLifecycleError("staged paired batch 缺少目标交易日")
            if batch_date > trade_date:
                return False
            if batch_date < trade_date:
                fail_paired_order_batch(
                    gate_session, comparison_run_id=comparison_run_id,
                )
                gate_session.commit()
                stale_staged_batch = True
    if stale_staged_batch:
        from ashare.ml.model_lifecycle_monitor import _cancel_all_pending_account_orders
        candidate_cleanup = _cancel_all_pending_account_orders(candidate_account_id)
        incumbent_cleanup = _cancel_all_pending_account_orders(incumbent_account_id)
        if (int(candidate_cleanup.get("failed", 0))
                or int(incumbent_cleanup.get("failed", 0))):
            return False
        return False

    finalize_batch_date = None
    with SessionLocal() as session:
        run = session.execute(text("""
            SELECT status,order_batch_trade_date,order_batch_status,
                   candidate_version_id,incumbent_version_id,
                   candidate_order_count,incumbent_order_count,
                   candidate_orders_sha256,incumbent_orders_sha256
            FROM ml_stock_pool_paired_comparison_runs
            WHERE id=:run FOR UPDATE
        """), {"run": comparison_run_id}).mappings().one_or_none()
        if run is None or run["status"] not in {"preparing", "running"}:
            return False
        batch_status = run["order_batch_status"] or "none"
        account_roles = (
            ("candidate", candidate_account_id, int(run["candidate_version_id"])),
            ("incumbent", incumbent_account_id, int(run["incumbent_version_id"])),
        )
        for role, account_id, version_id in account_roles:
            foreign_orders = session.execute(text("""
                SELECT COUNT(*) FROM paper_orders
                WHERE account_id=:account
                  AND (
                    model_comparison_run_id IS NULL
                    OR model_comparison_run_id<>:run
                    OR model_comparison_role IS NULL
                    OR model_comparison_role<>:role
                    OR model_version_id IS NULL
                    OR model_version_id<>:version
                  )
            """), {
                "account": account_id, "run": comparison_run_id,
                "role": role, "version": version_id,
            }).scalar_one()
            if int(foreign_orders or 0) > 0:
                raise ModelLifecycleError("paired account 存在非本 run/role/model 归因订单")
            if batch_status in {"none", "failed"}:
                history = session.execute(text("""
                    SELECT COUNT(*) AS order_count,
                           COALESCE(SUM(filled_quantity),0) AS filled_quantity
                    FROM paper_orders
                    WHERE account_id=:account
                      AND model_comparison_run_id=:run
                      AND model_comparison_role=:role
                      AND model_version_id=:version
                """), {
                    "account": account_id, "run": comparison_run_id,
                    "role": role, "version": version_id,
                }).mappings().one()
                if batch_status == "none" and int(history["order_count"] or 0) > 0:
                    raise ModelLifecycleError("paired run 缺少批次证据但账户已有历史订单")
                if batch_status == "failed" and int(history["filled_quantity"] or 0) > 0:
                    raise ModelLifecycleError("failed paired batch 已产生部分成交，拒绝继续比较")
        if batch_status in {"preparing", "staged"}:
            complete = bool(
                run["order_batch_trade_date"]
                and run["candidate_orders_sha256"]
                and run["incumbent_orders_sha256"]
            )
            if batch_status == "staged" and not complete:
                raise ModelLifecycleError("staged paired batch 缺少完整日期或双侧 digest")
            if complete:
                expected = (
                    ("candidate", candidate_account_id, int(run["candidate_version_id"]),
                     int(run["candidate_order_count"]), run["candidate_orders_sha256"]),
                    ("incumbent", incumbent_account_id, int(run["incumbent_version_id"]),
                     int(run["incumbent_order_count"]), run["incumbent_orders_sha256"]),
                )
                for role, account_id, version_id, count, digest in expected:
                    rows = session.execute(text("""
                        SELECT code,side,quantity,limit_price,status,expires_on,created_at,
                               client_order_id
                        FROM paper_orders
                        WHERE account_id=:account
                          AND model_comparison_run_id=:run
                          AND model_comparison_role=:role
                          AND model_version_id=:version
                        ORDER BY code,side,client_order_id
                    """), {
                        "account": account_id, "run": comparison_run_id,
                        "role": role, "version": version_id,
                    }).mappings().all()
                    from datetime import date, datetime, time
                    role_prefix = f"paired-{comparison_run_id}-{role}-{version_id}-"
                    batch_rows = []
                    historical_statuses = {
                        "pending", "partially_filled", "filled", "cancelled", "rejected", "expired",
                    }
                    for row in rows:
                        client_order_id = row["client_order_id"]
                        if (not isinstance(client_order_id, str)
                                or not client_order_id.startswith(role_prefix)):
                            raise ModelLifecycleError("paired batch 订单客户端归属异常，拒绝执行或恢复")
                        date_text = client_order_id[len(role_prefix):len(role_prefix) + 10]
                        try:
                            order_trade_date = date.fromisoformat(date_text)
                        except ValueError as exc:
                            raise ModelLifecycleError("paired batch 订单客户端交易日期无效") from exc
                        expected_order_prefix = f"{role_prefix}{order_trade_date.isoformat()}-"
                        order_day_start = datetime.combine(order_trade_date, time.min)
                        if (client_order_id != f"{expected_order_prefix}{row['code']}-{row['side']}"
                                or row["expires_on"] != order_trade_date
                                or row["created_at"] >= order_day_start
                                or row["status"] not in historical_statuses):
                            raise ModelLifecycleError("paired batch 历史订单归属、状态或有效日期异常")
                        if order_trade_date == run["order_batch_trade_date"]:
                            batch_rows.append(row)
                    allowed_batch_statuses = (
                        {"pending"} if batch_status == "preparing"
                        else historical_statuses
                    )
                    if any(row["status"] not in allowed_batch_statuses for row in batch_rows):
                        raise ModelLifecycleError("paired batch 当前批次订单状态异常，拒绝执行或恢复")
                    actual_plan = [{
                        "code": row["code"], "side": row["side"],
                        "quantity": int(row["quantity"]), "limit_price": row["limit_price"],
                    } for row in batch_rows]
                    if len(actual_plan) != count or paired_order_plan_sha256(actual_plan) != digest:
                        if batch_status == "staged":
                            raise ModelLifecycleError("staged paired batch 订单内容与摘要不一致")
                        complete = False
                        break
                if complete and batch_status == "staged":
                    return True
                if complete:
                    finalize_batch_date = run["order_batch_trade_date"]
        elif batch_status not in {"none", "failed", "executed"}:
            raise ModelLifecycleError("paired order batch 状态无效")

        candidate_pending = session.execute(text("""
            SELECT COUNT(*) FROM paper_orders
            WHERE account_id=:account AND status IN ('pending','partially_filled')
        """), {"account": candidate_account_id}).scalar_one()
        incumbent_pending = session.execute(text("""
            SELECT COUNT(*) FROM paper_orders
            WHERE account_id=:account AND status IN ('pending','partially_filled')
        """), {"account": incumbent_account_id}).scalar_one()
        if batch_status == "executed" and (
            int(candidate_pending or 0) > 0 or int(incumbent_pending or 0) > 0
        ):
            raise ModelLifecycleError("executed paired batch 仍有未结订单")
        needs_cleanup = (
            finalize_batch_date is None
            and (batch_status in {"preparing", "none", "failed"}
                 and (int(candidate_pending or 0) > 0
                      or int(incumbent_pending or 0) > 0
                      or batch_status == "preparing"
                      or batch_status == "failed"))
        )
    if finalize_batch_date is not None:
        with SessionLocal() as write_session:
            with write_session.begin():
                finalize_paired_order_batch(
                    write_session, comparison_run_id=comparison_run_id,
                    trade_date=finalize_batch_date,
                )
        return True
    if not needs_cleanup:
        return True

    from ashare.ml.model_lifecycle_monitor import _cancel_all_pending_account_orders
    candidate_cleanup = _cancel_all_pending_account_orders(candidate_account_id)
    incumbent_cleanup = _cancel_all_pending_account_orders(incumbent_account_id)
    if (int(candidate_cleanup.get("failed", 0))
            or int(incumbent_cleanup.get("failed", 0))):
        return False
    with SessionLocal() as session:
        with session.begin():
            fail_paired_order_batch(session, comparison_run_id=comparison_run_id)
    return True




def _execute_paired_incumbent_side(
    *,
    model: dict,
    history,
    latest_date,
    source: str,
    adjust_type: str,
    owner_id: str,
    pool_id: str,
    horizon_days: int,
    account_id: str,
    comparison_run_id: int,
    model_version_id: int,
    limit_source: str,
) -> dict:
    """Execute the pinned incumbent account on the candidate's exact market date."""
    from sqlalchemy import select
    from ashare.database import DailyBar
    from ashare.ml.stock_pool_pipeline import recommend_stock_pool
    from ashare.paper_trading.service import execute_paper_orders_for_day

    deployment = model.get("deployment_params")
    if not isinstance(deployment, dict):
        raise ModelLifecycleError("incumbent 模型缺少部署参数")
    top_n = deployment.get("top_n")
    threshold = deployment.get("min_probability")
    if (isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 100
            or isinstance(threshold, bool) or not isinstance(threshold, (int, float))
            or not 0 <= float(threshold) <= 1):
        raise ModelLifecycleError("incumbent 模型部署参数无效")
    serving_model = _build_daily_serving_model(
        model, history, owner_id=owner_id, pool_id=pool_id,
        horizon_days=horizon_days, as_of_date=latest_date,
        source=source, adjust_type=adjust_type,
    )
    paired_args = {
        "paired_comparison_run_id": comparison_run_id,
        "paired_comparison_role": "incumbent",
        "paired_model_version_id": model_version_id,
    }
    with SessionLocal() as session:
        active_orders = session.execute(text("""
            SELECT DISTINCT code FROM paper_orders
            WHERE account_id=:account AND status IN ('pending','partially_filled')
        """), {"account": account_id}).scalars().all()
        if active_orders:
            limit_statement = text("""
                SELECT COUNT(DISTINCT code) FROM daily_price_limits
                WHERE code IN :codes AND trade_date=:trade_date AND source=:source
            """).bindparams(bindparam("codes", expanding=True))
            available_limits = session.execute(
                limit_statement, {"codes": list(active_orders),
                                  "trade_date": latest_date, "source": limit_source}
            ).scalar_one()
            if int(available_limits or 0) != len(set(active_orders)):
                return {"fills": 0, "orders_created": 0, "deferred": True, "skipped": 1}

    executed = execute_paper_orders_for_day(
        latest_date, bar_source=source, limit_source=limit_source,
        account_id=account_id, slippage_rate=Decimal("0.001"), **paired_args,
    )
    fills = sum(
        1 for item in executed.get("orders", [])
        if item.get("status") in {"filled", "partially_filled"}
    )
    with SessionLocal() as session:
        remaining = session.execute(text("""
            SELECT COUNT(*) FROM paper_orders
            WHERE account_id=:account
              AND status IN ('pending','partially_filled')
        """), {"account": account_id}).scalar_one()
    if int(remaining or 0) > 0:
        return {"fills": fills, "orders_created": 0, "deferred": True, "skipped": 0,
                "plan": [], "next_date": None}

    with SessionLocal() as session:
        next_date = session.execute(text("""
            SELECT MIN(trade_date) FROM trade_calendar
            WHERE market='cn' AND is_open=1 AND trade_date>:latest_date
        """), {"latest_date": latest_date}).scalar_one_or_none()
        account = session.execute(text("""
            SELECT cash_balance,reserved_cash,status FROM paper_accounts
            WHERE id=:account
        """), {"account": account_id}).mappings().one_or_none()
        positions = session.execute(text("""
            SELECT code,quantity,sellable_quantity FROM paper_positions
            WHERE account_id=:account AND quantity>0
        """), {"account": account_id}).mappings().all()
    if account is None or account["status"] != "active":
        raise ModelLifecycleError("incumbent 基准模拟账户已停用")
    if next_date is None or next_date <= now_shanghai_naive().date():
        return {"fills": fills, "orders_created": 0, "deferred": False, "skipped": 1}

    codes = sorted(set(model["stock_pool"]) | {row["code"] for row in positions})
    with SessionLocal() as session:
        raw_rows = session.execute(
            select(DailyBar.code, DailyBar.close).where(
                DailyBar.code.in_(codes),
                DailyBar.trade_date == latest_date,
                DailyBar.source == source,
                DailyBar.adjust_type == "none",
                DailyBar.quality_status == "passed",
            )
        ).mappings().all()
    raw_prices = {str(row["code"]): Decimal(str(row["close"])) for row in raw_rows}
    if set(codes) - set(raw_prices):
        raise ModelLifecycleError("incumbent 持仓或股票池缺少质量审核通过的未复权收盘价")

    cash_balance = Decimal(str(account["cash_balance"]))
    reserved_cash = Decimal(str(account["reserved_cash"]))
    market_value = sum(
        (Decimal(str(row["quantity"])) * raw_prices[str(row["code"])]
         for row in positions), Decimal("0")
    )
    recommendations = recommend_stock_pool(
        history, serving_model, limit=int(top_n),
        min_probability=float(threshold),
    )
    plan = build_rollout_order_plan(
        recommendations=recommendations, positions=positions,
        prices=raw_prices, equity=cash_balance + market_value,
        available_cash=cash_balance - reserved_cash, top_n=int(top_n),
    )
    return {
        "fills": fills, "orders_created": 0, "deferred": False, "skipped": 0,
        "plan": plan, "next_date": next_date,
    }


def _submit_paired_incumbent_order_plan(
    *, plan: list[dict], next_date, account_id: str,
    comparison_run_id: int, model_version_id: int,
) -> int:
    from ashare.paper_trading.service import submit_limit_order
    created = 0
    for item in plan:
        client_order_id = (
            f"paired-{comparison_run_id}-incumbent-{model_version_id}-"
            f"{next_date.isoformat()}-{item['code']}-{item['side']}"
        )
        submit_limit_order(
            account_id=account_id, client_order_id=client_order_id,
            code=item["code"], side=item["side"],
            quantity=int(item["quantity"]), limit_price=item["limit_price"],
            reason=(
                f"stock-pool-pair:{comparison_run_id}:incumbent:{model_version_id}; "
                "automated incumbent rebalance"
            ),
            expires_on=next_date, slippage_rate=Decimal("0.001"),
            paired_comparison_run_id=comparison_run_id,
            paired_comparison_role="incumbent",
            paired_model_version_id=model_version_id,
        )
        created += 1
    return created



def run_shadow_paper_execution() -> dict:
    """Execute yesterday's tagged orders and stage next-session candidate orders."""
    from sqlalchemy import select
    from ashare.database import DailyBar
    from ashare.ml.model_lifecycle_runtime import load_shadow_candidate_model
    from ashare.ml.stock_pool_pipeline import recommend_stock_pool
    from ashare.ml.api import _load_recent_verified_stock_pool_bars
    from ashare.paper_trading.service import (
        execute_paper_orders_for_day, submit_limit_order,
    )

    limit_source = os.getenv("STOCK1_PRICE_LIMIT_PROVIDER", "baostock").strip().lower()
    bar_limit_source = os.getenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock").strip().lower()
    results = {"rollouts": 0, "orders_created": 0, "fills": 0,
               "skipped": 0, "deferred": 0, "failed": 0, "failures": [],
               "rolled_back": 0, "cancellation_failures": 0}
    with SessionLocal() as session:
        rollouts = session.execute(text("""
            SELECT l.owner_id,l.pool_id,l.horizon_days,l.candidate_version_id,
                   l.champion_version_id,l.previous_version_id,l.rollout_state,
                   CASE WHEN l.rollout_state='shadow'
                        THEN l.candidate_version_id ELSE l.champion_version_id
                   END AS execution_version_id,
                   (SELECT MAX(x.created_at) FROM ml_stock_pool_model_audit x
                    WHERE x.owner_id=l.owner_id AND x.pool_id=l.pool_id
                      AND x.horizon_days=l.horizon_days AND x.action='promoted'
                      AND x.to_version_id=CASE WHEN l.rollout_state='shadow'
                            THEN l.candidate_version_id ELSE l.champion_version_id END
                   ) AS promoted_at,
                   b.account_id,
                   pr.id AS comparison_run_id,
                   pr.incumbent_version_id AS paired_incumbent_version_id,
                   pr.execution_fingerprint AS paired_execution_fingerprint,
                   pr.common_start_date AS paired_common_start_date,
                   pca.account_id AS paired_candidate_account_id,
                   pai.account_id AS incumbent_account_id,
                   ia.status AS incumbent_account_status
            FROM ml_stock_pool_model_lifecycle l
            JOIN ml_stock_pool_rollout_accounts b
              ON b.owner_id=l.owner_id AND b.pool_id=l.pool_id
             AND b.horizon_days=l.horizon_days
             AND b.candidate_version_id=CASE WHEN l.rollout_state='shadow'
                   THEN l.candidate_version_id ELSE l.champion_version_id END
            JOIN paper_accounts a ON a.id=b.account_id AND a.status='active'
            LEFT JOIN ml_stock_pool_paired_comparison_runs pr
              ON pr.owner_id=l.owner_id AND pr.pool_id=l.pool_id
             AND pr.horizon_days=l.horizon_days
             AND pr.candidate_version_id=CASE WHEN l.rollout_state='shadow'
                   THEN l.candidate_version_id ELSE l.champion_version_id END
             AND pr.status IN ('preparing','running')
            LEFT JOIN ml_stock_pool_paired_comparison_accounts pca
              ON pca.comparison_run_id=pr.id AND pca.role='candidate'
             AND pca.account_id=b.account_id
            LEFT JOIN ml_stock_pool_paired_comparison_accounts pai
              ON pai.comparison_run_id=pr.id AND pai.role='incumbent'
            LEFT JOIN paper_accounts ia ON ia.id=pai.account_id
            WHERE l.rollout_state='shadow'
               OR (l.rollout_state='active' AND EXISTS (
                    SELECT 1 FROM ml_stock_pool_model_audit promoted
                    WHERE promoted.owner_id=l.owner_id AND promoted.pool_id=l.pool_id
                      AND promoted.horizon_days=l.horizon_days
                      AND promoted.action='promoted'
                      AND promoted.to_version_id=l.champion_version_id
                   ) AND NOT EXISTS (
                    SELECT 1 FROM ml_stock_pool_model_audit done
                    WHERE done.owner_id=l.owner_id AND done.pool_id=l.pool_id
                      AND done.horizon_days=l.horizon_days
                      AND done.action='promotion_observation_done'
                      AND done.to_version_id=l.champion_version_id
                   ))
            ORDER BY l.owner_id,l.pool_id,l.horizon_days
        """)).mappings().all()
    for rollout in rollouts:
        try:
            results["rollouts"] += 1
            owner_id = str(rollout["owner_id"])
            pool_id = rollout["pool_id"]
            horizon = int(rollout["horizon_days"])
            candidate_id = rollout["execution_version_id"]
            if candidate_id is not None:
                candidate_id = int(candidate_id)
            account_id = rollout["account_id"]
            with SessionLocal() as session:
                if rollout["rollout_state"] == "shadow":
                    model = load_shadow_candidate_model(
                        session, owner_id=owner_id, pool_id=pool_id, horizon_days=horizon,
                    )
                else:
                    from ashare.ml.model_lifecycle_runtime import load_champion_model
                    model = load_champion_model(
                        session, owner_id=owner_id, pool_id=pool_id, horizon_days=horizon,
                    )
            paired_run_id = rollout.get("comparison_run_id")
            incumbent_version_id = rollout.get("paired_incumbent_version_id")
            incumbent_account_id = rollout.get("incumbent_account_id")
            has_incumbent = (
                rollout.get("champion_version_id") is not None
                if rollout["rollout_state"] == "shadow"
                else rollout.get("previous_version_id") is not None
            )
            incumbent_model = None
            if not has_incumbent and paired_run_id is not None:
                raise ModelLifecycleError("无 incumbent 的首个 champion 不得绑定 paired baseline")
            if has_incumbent:
                expected_incumbent = (
                    int(rollout["champion_version_id"])
                    if rollout["rollout_state"] == "shadow"
                    else int(rollout["previous_version_id"])
                )
                if (paired_run_id is None or incumbent_version_id is None
                        or int(incumbent_version_id) != expected_incumbent
                        or rollout.get("paired_candidate_account_id") != account_id
                        or not incumbent_account_id
                        or rollout.get("incumbent_account_status") != "active"
                        or rollout.get("paired_common_start_date") is None):
                    raise ModelLifecycleError("存在 incumbent 但 paired comparison run/双账户绑定不完整")
                from ashare.ml.model_lifecycle_runtime import _load_version_artifact
                from ashare.ml.model_lifecycle_comparison import _verified_execution_contract
                expected_state = (
                    "champion" if rollout["rollout_state"] == "shadow" else "previous"
                )
                with SessionLocal() as session:
                    incumbent_model = _load_version_artifact(
                        session, version_id=expected_incumbent, owner_id=owner_id,
                        pool_id=pool_id, horizon_days=horizon,
                        expected_state=expected_state,
                    )
                contract_source, contract_adjust, contract_fingerprint = _verified_execution_contract(
                    model, incumbent_model, horizon_days=horizon,
                )
                if (contract_source != model.get("data_source", "baostock")
                        or contract_adjust != model.get("adjust_type", "qfq")
                        or contract_fingerprint != rollout.get("paired_execution_fingerprint")):
                    raise ModelLifecycleError("candidate/incumbent 执行契约与 paired run 指纹不一致")
            if rollout["rollout_state"] == "active":
                promoted_at = rollout["promoted_at"]
                if promoted_at is None:
                    raise ModelLifecycleError("晋级后冠军缺少 promoted 审计时间")
                with SessionLocal() as session:
                    stale_pending = session.execute(text("""
                        SELECT COUNT(*) FROM paper_orders
                        WHERE account_id=:account
                          AND status IN ('pending','partially_filled')
                          AND created_at<=:promoted_at
                    """), {"account": account_id,
                           "promoted_at": promoted_at}).scalar_one()
                if int(stale_pending or 0) > 0:
                    # Pending orders created before promotion must be cancelled
                    # by lifecycle monitoring, never filled as champion orders.
                    results["deferred"] += 1
                    continue
            source = str(model.get("data_source", "baostock"))
            adjust_type = str(model.get("adjust_type", "qfq"))
            if limit_source != bar_limit_source or bar_limit_source != source:
                results["skipped"] += 1
                continue
            history, latest_date = _load_recent_verified_stock_pool_bars(
                model["stock_pool"], source, adjust_type,
            )
            if paired_run_id is not None and latest_date < rollout["paired_common_start_date"]:
                results["skipped"] += 1
                continue
            if paired_run_id is not None and not _paired_order_batch_ready(
                comparison_run_id=int(paired_run_id),
                candidate_account_id=account_id,
                incumbent_account_id=incumbent_account_id,
                trade_date=latest_date,
            ):
                results["skipped"] += 1
                continue
            deployment = model.get("deployment_params")
            if not isinstance(deployment, dict):
                raise ModelLifecycleError("候选模型缺少部署参数")
            top_n = deployment.get("top_n")
            threshold = deployment.get("min_probability")
            if (isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 100
                    or isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                    or not 0 <= threshold <= 1):
                raise ModelLifecycleError("候选模型部署参数无效")
            serving_model = _build_daily_serving_model(
                model, history, owner_id=owner_id, pool_id=pool_id,
                horizon_days=horizon, as_of_date=latest_date,
                source=source, adjust_type=adjust_type,
            )
            if not _paired_account_orders_have_limits(
                account_id=account_id, trade_date=latest_date, limit_source=limit_source,
            ):
                results["skipped"] += 1
                continue
            if paired_run_id is not None and not _paired_account_orders_have_limits(
                account_id=incumbent_account_id,
                trade_date=latest_date, limit_source=limit_source,
            ):
                # Preflight both sides before the first fill so missing price-limit
                # data cannot advance only one account for this comparison date.
                results["skipped"] += 1
                continue
            # The paper executor locks the dedicated account first, then the
            # lifecycle row for each fill transaction. This lock order is shared
            # with manual-mutation guards and avoids rollback/fill races.
            if paired_run_id is not None:
                executed = execute_paper_orders_for_day(
                    latest_date, bar_source=source, limit_source=limit_source,
                    account_id=account_id, slippage_rate=Decimal("0.001"),
                    paired_comparison_run_id=int(paired_run_id),
                    paired_comparison_role="candidate",
                    paired_model_version_id=int(candidate_id),
                )
            else:
                executed = execute_paper_orders_for_day(
                    latest_date, bar_source=source, limit_source=limit_source,
                    account_id=account_id, slippage_rate=Decimal("0.001"),
                    rollout_candidate_version_id=candidate_id,
                )
            results["fills"] += sum(
                1 for item in executed.get("orders", [])
                if item.get("status") in {"filled", "partially_filled"}
            )
            with SessionLocal() as session:
                remaining_active_orders = session.execute(text("""
                    SELECT COUNT(*) FROM paper_orders
                    WHERE account_id=:account
                      AND status IN ('pending','partially_filled')
                """), {"account": account_id}).scalar_one()
            candidate_deferred = int(remaining_active_orders or 0) > 0
            baseline_result = None
            if paired_run_id is not None:
                baseline_result = _execute_paired_incumbent_side(
                    model=incumbent_model, history=history, latest_date=latest_date,
                    source=source, adjust_type=adjust_type, owner_id=owner_id,
                    pool_id=pool_id, horizon_days=horizon,
                    account_id=incumbent_account_id,
                    comparison_run_id=int(paired_run_id),
                    model_version_id=int(incumbent_version_id),
                    limit_source=limit_source,
                )
                results["fills"] += int(baseline_result["fills"])
                results["skipped"] += int(baseline_result["skipped"])
                if candidate_deferred or baseline_result["deferred"]:
                    results["deferred"] += 1
                    continue
                from ashare.ml.model_lifecycle_comparison import mark_paired_order_batch_executed
                with SessionLocal() as batch_session:
                    with batch_session.begin():
                        mark_paired_order_batch_executed(
                            batch_session, comparison_run_id=int(paired_run_id),
                            trade_date=latest_date,
                        )
            elif candidate_deferred:
                results["deferred"] += 1
                continue
            with SessionLocal() as session:
                next_date = session.execute(text("""
                    SELECT MIN(trade_date) FROM trade_calendar
                    WHERE market='cn' AND is_open=1 AND trade_date>:latest_date
                """), {"latest_date": latest_date}).scalar_one_or_none()
                account = session.execute(text("""
                    SELECT cash_balance,reserved_cash,status FROM paper_accounts
                    WHERE id=:account
                """), {"account": account_id}).mappings().one_or_none()
                positions = session.execute(text("""
                    SELECT code,quantity,sellable_quantity FROM paper_positions
                    WHERE account_id=:account AND quantity>0
                """), {"account": account_id}).mappings().all()
            if account is None or account["status"] != "active":
                raise ModelLifecycleError("candidate 模拟账户已停用")
            if (next_date is None or next_date <= now_shanghai_naive().date()):
                results["skipped"] += 1
                continue
            codes = sorted(set(model["stock_pool"]) | {row["code"] for row in positions})
            with SessionLocal() as session:
                raw_rows = session.execute(
                    select(DailyBar.code, DailyBar.close).where(
                        DailyBar.code.in_(codes),
                        DailyBar.trade_date == latest_date,
                        DailyBar.source == source,
                        DailyBar.adjust_type == "none",
                        DailyBar.quality_status == "passed",
                    )
                ).mappings().all()
            raw_prices = {
                str(row["code"]): Decimal(str(row["close"]))
                for row in raw_rows
            }
            if set(codes) - set(raw_prices):
                results["skipped"] += 1
                continue
            if paired_run_id is not None:
                from ashare.ml.model_lifecycle_nav import reconstruct_daily_nav
                from ashare.ml.model_lifecycle_comparison import record_paired_nav

                with SessionLocal() as market_session:
                    price_limit_rows = market_session.execute(text("""
                        SELECT code,trade_date,source,upper_limit,lower_limit,security_status
                        FROM daily_price_limits
                        WHERE code IN :codes AND trade_date=:trade_date AND source=:source
                        ORDER BY code
                    """).bindparams(bindparam("codes", expanding=True)), {
                        "codes": sorted(set(model["stock_pool"])),
                        "trade_date": latest_date, "source": limit_source,
                    }).mappings().all()
                market_input_sha256 = _paired_market_input_sha256(
                    history, stock_pool=model["stock_pool"], trade_date=latest_date,
                    source=source, adjust_type=adjust_type,
                    limit_source=limit_source, raw_prices=raw_prices,
                    price_limits=price_limit_rows,
                )

                def _paired_evidence(account, role, version_id):
                    with SessionLocal() as nav_session:
                        rebuilt = reconstruct_daily_nav(
                            nav_session, account_id=account, trade_date=latest_date,
                            source=source, adjust_type="none", limit_source=limit_source,
                            market_input_sha256=market_input_sha256,
                            paired_comparison_run_id=int(paired_run_id),
                            paired_role=role, paired_model_version_id=int(version_id),
                        )
                    return {
                        "account_id": account,
                        "trade_date": latest_date,
                        "data_quality_passed": rebuilt["data_quality_passed"],
                        "ledger_reconciled": rebuilt["ledger_reconciled"],
                        "execution_complete": rebuilt["execution_complete"],
                        "external_cash_flow_count": rebuilt["external_cash_flow_count"],
                        "unattributed_order_count": rebuilt["unattributed_order_count"],
                        "invalid_fee_count": rebuilt["invalid_fee_count"],
                        "initial_cash": rebuilt["initial_cash"],
                        "cash": rebuilt["cash"],
                        "market_value": rebuilt["market_value"],
                        "nav": rebuilt["nav"],
                        "execution_fingerprint": rollout["paired_execution_fingerprint"],
                        "input_sha256": rebuilt["input_sha256"],
                        "market_input_sha256": rebuilt["market_input_sha256"],
                        "ledger_sha256": rebuilt["ledger_sha256"],
                    }

                candidate_nav_evidence = _paired_evidence(
                    account_id, "candidate", candidate_id,
                )
                incumbent_nav_evidence = _paired_evidence(
                    incumbent_account_id, "incumbent", incumbent_version_id,
                )
                with SessionLocal() as nav_session:
                    with nav_session.begin():
                        record_paired_nav(
                            nav_session, comparison_run_id=int(paired_run_id),
                            trade_date=latest_date,
                            candidate_evidence=candidate_nav_evidence,
                            incumbent_evidence=incumbent_nav_evidence,
                        )
            cash_balance = Decimal(str(account["cash_balance"]))
            reserved_cash = Decimal(str(account["reserved_cash"]))
            market_value = sum(
                (Decimal(str(row["quantity"])) * raw_prices[str(row["code"])]
                 for row in positions), Decimal("0")
            )
            equity = cash_balance + market_value
            recommendations = recommend_stock_pool(
                history, serving_model, limit=int(top_n),
                min_probability=float(threshold),
            )
            plan = build_rollout_order_plan(
                recommendations=recommendations, positions=positions,
                prices=raw_prices, equity=equity,
                available_cash=cash_balance - reserved_cash, top_n=int(top_n),
            )
            if paired_run_id is not None:
                if baseline_result is None or baseline_result["next_date"] != next_date:
                    raise ModelLifecycleError("candidate/incumbent 下一交易日不一致，拒绝单边下单")
                from ashare.ml.model_lifecycle_comparison import (
                    begin_paired_order_batch, mark_paired_order_batch_side,
                    finalize_paired_order_batch, paired_order_plan_sha256,
                )
                with SessionLocal() as batch_session:
                    with batch_session.begin():
                        begin_paired_order_batch(
                            batch_session, comparison_run_id=int(paired_run_id),
                            trade_date=next_date,
                        )
                baseline_created = _submit_paired_incumbent_order_plan(
                    plan=baseline_result["plan"], next_date=next_date,
                    account_id=incumbent_account_id,
                    comparison_run_id=int(paired_run_id),
                    model_version_id=int(incumbent_version_id),
                )
                results["orders_created"] += baseline_created
                with SessionLocal() as batch_session:
                    with batch_session.begin():
                        mark_paired_order_batch_side(
                            batch_session, comparison_run_id=int(paired_run_id),
                            trade_date=next_date, role="incumbent",
                            order_count=len(baseline_result["plan"]),
                            orders_sha256=paired_order_plan_sha256(baseline_result["plan"]),
                        )
            tag = f"stock-pool-model:{candidate_id}"
            for item in plan:
                client_order_id = (
                    f"rollout-{candidate_id}-{next_date.isoformat()}-"
                    f"{item['code']}-{item['side']}"
                )
                if paired_run_id is not None:
                    submit_limit_order(
                        account_id=account_id,
                        client_order_id=(
                            f"paired-{paired_run_id}-candidate-{candidate_id}-"
                            f"{next_date.isoformat()}-{item['code']}-{item['side']}"
                        ),
                        code=item["code"], side=item["side"],
                        quantity=int(item["quantity"]), limit_price=item["limit_price"],
                        reason=(
                            f"stock-pool-pair:{paired_run_id}:candidate:{candidate_id}; "
                            "automated candidate rebalance"
                        ),
                        expires_on=next_date, slippage_rate=Decimal("0.001"),
                        paired_comparison_run_id=int(paired_run_id),
                        paired_comparison_role="candidate",
                        paired_model_version_id=int(candidate_id),
                    )
                else:
                    submit_limit_order(
                        account_id=account_id,
                        client_order_id=client_order_id,
                        code=item["code"], side=item["side"],
                        quantity=int(item["quantity"]), limit_price=item["limit_price"],
                        reason=f"{tag}; automated candidate rebalance",
                        expires_on=next_date, slippage_rate=Decimal("0.001"),
                        rollout_candidate_version_id=candidate_id,
                    )
                results["orders_created"] += 1
            if paired_run_id is not None:
                with SessionLocal() as batch_session:
                    with batch_session.begin():
                        mark_paired_order_batch_side(
                            batch_session, comparison_run_id=int(paired_run_id),
                            trade_date=next_date, role="candidate",
                            order_count=len(plan),
                            orders_sha256=paired_order_plan_sha256(plan),
                        )
                        finalize_paired_order_batch(
                            batch_session, comparison_run_id=int(paired_run_id),
                            trade_date=next_date,
                        )

        except (ModelLifecycleError, ValueError, KeyError, TypeError) as exc:
            _record_rollout_failure(results, rollout, exc)
            rollback = _rollback_failed_rollout(
                owner_id=owner_id, pool_id=pool_id, horizon_days=horizon,
                candidate_version_id=candidate_id, account_id=account_id,
                reason=f"自动灰度模拟执行失败：{type(exc).__name__}",
                rollout_state=str(rollout.get("rollout_state", "shadow")),
                expected_previous_version_id=rollout.get("previous_version_id"),
            )
            if rollback["rolled_back"]:
                results["rolled_back"] += 1
                if rollout.get("incumbent_account_id"):
                    from ashare.ml.model_lifecycle_monitor import _cancel_all_pending_account_orders
                    baseline_cleanup = _cancel_all_pending_account_orders(
                        rollout["incumbent_account_id"]
                    )
                    results["cancellation_failures"] += int(baseline_cleanup.get("failed", 0))
            results["cancellation_failures"] += rollback["cancellation_failures"]
    return results
