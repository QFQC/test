"""Coordinated, durable checkpoints for A-share backtests.

V17.4 account snapshots remain supported. V17.5 adds a versioned engine-state
container, input fingerprinting, integrity verification and atomic JSON storage.
The engine loop must checkpoint only at a completed-session boundary; the
container deliberately does not pretend to resume a loop that has not wired in
all of its local state.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import date, datetime
from math import isfinite
from pathlib import Path
from typing import Any, Mapping

from .models import BacktestError

SCHEMA_VERSION = 1                 # V17.4 account checkpoint compatibility
ENGINE_SCHEMA_VERSION = 1          # V17.5 engine checkpoint envelope


def _json_safe(value: Any):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, set):
        normalized = [_json_safe(v) for v in value]
        return sorted(
            normalized,
            key=lambda item: json.dumps(
                item, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            ),
        )
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and not isfinite(value):
            raise BacktestError("检查点不能包含 NaN/Infinity")
        return value
    # numpy scalar support without importing numpy at module import time.
    if hasattr(value, "item"):
        return _json_safe(value.item())
    raise BacktestError(f"检查点包含不支持的类型：{type(value).__name__}")


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        _json_safe(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")


def fingerprint_payload(value: Mapping[str, Any]) -> str:
    """Stable SHA-256 for normalized config/data identity supplied by caller."""
    if not isinstance(value, Mapping):
        raise BacktestError("检查点指纹必须是 Mapping")
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def fingerprint_file(path: str | os.PathLike, *, chunk_size: int = 1024 * 1024) -> dict:
    """Return path-independent content identity for a local input file."""
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise BacktestError(f"检查点输入文件不存在：{file_path}")
    digest = hashlib.sha256()
    size = 0
    try:
        with file_path.open("rb") as stream:
            while True:
                chunk = stream.read(chunk_size)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
    except OSError as exc:
        raise BacktestError(f"读取检查点输入文件失败：{file_path}: {exc}") from exc
    return {"sha256": digest.hexdigest(), "size_bytes": size}


def export_backtest_checkpoint(portfolio, broker, sleeve_ledger=None, *,
                               current_date=None, scheduler_state=None) -> dict:
    """Build one JSON-serializable V17.4-compatible account checkpoint."""
    if portfolio is not broker.portfolio:
        raise BacktestError("Broker 与检查点 Portfolio 必须引用同一个物理账户")
    state = {
        "schema_version": SCHEMA_VERSION,
        "current_date": current_date.isoformat() if isinstance(current_date, date) else current_date,
        "portfolio": portfolio.export_state(),
        "broker": broker.export_state(),
        "sleeve_ledger": sleeve_ledger.export_state() if sleeve_ledger is not None else None,
        "scheduler_state": _json_safe(scheduler_state or {}),
    }
    return state


def restore_backtest_checkpoint(state: Mapping[str, Any], portfolio, broker,
                                 sleeve_ledger=None) -> dict:
    """Restore account components and reject cross-ledger inconsistencies."""
    if not isinstance(state, Mapping) or state.get("schema_version") != SCHEMA_VERSION:
        raise BacktestError("回测检查点版本无效或不受支持")
    if portfolio is not broker.portfolio:
        raise BacktestError("Broker 与恢复目标 Portfolio 必须引用同一个物理账户")
    if not isinstance(state.get("portfolio"), Mapping) or not isinstance(state.get("broker"), Mapping):
        raise BacktestError("回测检查点缺少 Portfolio/Broker 状态")
    if state.get("sleeve_ledger") is not None and sleeve_ledger is None:
        raise BacktestError("检查点包含策略袖套，但未提供恢复目标 sleeve_ledger")
    if state.get("sleeve_ledger") is None and sleeve_ledger is not None:
        raise BacktestError("恢复目标启用了策略袖套，但检查点没有对应状态")

    # Restore is transactional for callers that reuse these objects after an error.
    portfolio_before = portfolio.export_state()
    broker_before = broker.export_state()
    sleeve_before = sleeve_ledger.export_state() if sleeve_ledger is not None else None
    try:
        portfolio.restore_state(dict(state["portfolio"]))
        broker.restore_state(dict(state["broker"]))
        sleeve_state = state.get("sleeve_ledger")
        if sleeve_state is not None:
            sleeve_ledger.restore_state(dict(sleeve_state))
            _assert_cash(portfolio, sleeve_ledger)
            _assert_positions(portfolio, sleeve_ledger)
            _assert_receivables(portfolio, sleeve_ledger)
    except Exception:
        portfolio.restore_state(portfolio_before)
        broker.restore_state(broker_before)
        if sleeve_ledger is not None:
            sleeve_ledger.restore_state(sleeve_before)
        raise
    return {
        "current_date": state.get("current_date"),
        "scheduler_state": dict(state.get("scheduler_state") or {}),
    }


def build_engine_checkpoint(*, account_state: Mapping[str, Any],
                            next_calendar_index: int, calendar_dates,
                            runtime_state: Mapping[str, Any],
                            input_fingerprint: str, run_id: str) -> dict:
    """Build an engine checkpoint at a *completed trading-session* boundary.

    runtime_state must contain every mutable run-local accumulator needed by
    the engine (pending queue, corporate-action entitlements, risk watermarks,
    warning de-duplication sets and result curves/logs). This API validates and
    persists those values; callers must not omit state required by their loop.
    """
    if isinstance(next_calendar_index, bool) or not isinstance(next_calendar_index, int):
        raise BacktestError("交易日历游标必须是整数")
    dates = [d.isoformat() if isinstance(d, date) else str(d) for d in calendar_dates]
    try:
        parsed_dates = [date.fromisoformat(item) for item in dates]
    except (TypeError, ValueError) as exc:
        raise BacktestError("检查点交易日历包含无效日期") from exc
    if any(parsed_dates[i] >= parsed_dates[i + 1] for i in range(len(parsed_dates) - 1)):
        raise BacktestError("检查点交易日历必须严格递增且不能重复")
    if not 0 <= next_calendar_index <= len(dates):
        raise BacktestError("交易日历游标超出范围")
    if not isinstance(account_state, Mapping) or not isinstance(runtime_state, Mapping):
        raise BacktestError("引擎检查点缺少账户状态或运行时状态")
    if not isinstance(input_fingerprint, str) or len(input_fingerprint) != 64:
        raise BacktestError("输入指纹必须是 SHA-256 十六进制字符串")
    try:
        int(input_fingerprint, 16)
    except ValueError as exc:
        raise BacktestError("输入指纹不是有效 SHA-256") from exc
    if not isinstance(run_id, str) or not run_id.strip():
        raise BacktestError("run_id 不能为空")
    if next_calendar_index > 0:
        expected_last = dates[next_calendar_index - 1]
    else:
        expected_last = None
    payload = {
        "engine_schema_version": ENGINE_SCHEMA_VERSION,
        "run_id": run_id,
        "input_fingerprint": input_fingerprint,
        "calendar_dates": dates,
        "next_calendar_index": next_calendar_index,
        "last_completed_date": expected_last,
        "account_state": _json_safe(account_state),
        "runtime_state": _json_safe(runtime_state),
    }
    payload["integrity_sha256"] = hashlib.sha256(_canonical_json(payload)).hexdigest()
    return payload


def validate_engine_checkpoint(state: Mapping[str, Any], *,
                               expected_fingerprint: str,
                               expected_calendar_dates,
                               expected_run_id: str | None = None) -> dict:
    """Verify schema, integrity, exact calendar and immutable input identity."""
    if not isinstance(state, Mapping) or state.get("engine_schema_version") != ENGINE_SCHEMA_VERSION:
        raise BacktestError("引擎检查点版本无效或不受支持")
    raw = dict(state)
    supplied_digest = raw.pop("integrity_sha256", None)
    actual_digest = hashlib.sha256(_canonical_json(raw)).hexdigest()
    if not isinstance(supplied_digest, str) or supplied_digest != actual_digest:
        raise BacktestError("引擎检查点完整性校验失败，文件可能损坏或被修改")
    if state.get("input_fingerprint") != expected_fingerprint:
        raise BacktestError("回测配置或输入数据指纹发生变化，拒绝续跑")
    expected_dates = [d.isoformat() if isinstance(d, date) else str(d) for d in expected_calendar_dates]
    try:
        parsed_dates = [date.fromisoformat(item) for item in expected_dates]
    except (TypeError, ValueError) as exc:
        raise BacktestError("当前交易日历包含无效日期") from exc
    if any(parsed_dates[i] >= parsed_dates[i + 1] for i in range(len(parsed_dates) - 1)):
        raise BacktestError("当前交易日历必须严格递增且不能重复")
    if state.get("calendar_dates") != expected_dates:
        raise BacktestError("交易日历与检查点不一致，拒绝续跑")
    if not isinstance(state.get("run_id"), str) or not state["run_id"].strip():
        raise BacktestError("检查点 run_id 无效")
    if expected_run_id is not None and state.get("run_id") != expected_run_id:
        raise BacktestError("run_id 不一致，拒绝加载其他回测任务的检查点")
    cursor = state.get("next_calendar_index")
    if isinstance(cursor, bool) or not isinstance(cursor, int) or not 0 <= cursor <= len(expected_dates):
        raise BacktestError("引擎检查点交易日历游标无效")
    expected_last = expected_dates[cursor - 1] if cursor else None
    if state.get("last_completed_date") != expected_last:
        raise BacktestError("引擎检查点最后完成日期与交易日历游标不一致")
    if not isinstance(state.get("account_state"), Mapping) or not isinstance(state.get("runtime_state"), Mapping):
        raise BacktestError("引擎检查点缺少账户或运行时状态")
    if not isinstance(state.get("input_fingerprint"), str) or len(state["input_fingerprint"]) != 64:
        raise BacktestError("检查点输入指纹格式无效")
    try:
        int(state["input_fingerprint"], 16)
    except ValueError as exc:
        raise BacktestError("检查点输入指纹不是有效 SHA-256") from exc
    account = state["account_state"]
    if account.get("schema_version") != SCHEMA_VERSION:
        raise BacktestError("检查点账户快照版本不受支持")
    if account.get("current_date") != expected_last:
        raise BacktestError("检查点账户日期与引擎交易日历游标不一致")
    scheduler = account.get("scheduler_state")
    runtime = state["runtime_state"]
    if not isinstance(scheduler, Mapping):
        raise BacktestError("检查点缺少 Broker 调度器状态")
    scheduler_ids = scheduler.get("pending_order_ids")
    runtime_ids = runtime.get("pending_order_ids")
    if not isinstance(scheduler_ids, list) or not isinstance(runtime_ids, list):
        raise BacktestError("检查点待处理订单队列格式无效")
    if scheduler_ids != runtime_ids:
        raise BacktestError("检查点账户调度队列与引擎待处理订单队列不一致")
    return {
        "run_id": state["run_id"],
        "next_calendar_index": cursor,
        "last_completed_date": expected_last,
        "account_state": dict(state["account_state"]),
        "runtime_state": dict(state["runtime_state"]),
    }


class BacktestCheckpointStore:
    """Atomic JSON checkpoint storage; never touches the backtest database."""

    @staticmethod
    def save(path: str | os.PathLike, state: Mapping[str, Any]) -> Path:
        target = Path(path).expanduser()
        parent = target.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
            content = _canonical_json(state) + b"\n"
            fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(parent))
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
                # Persist the directory entry as well as the file contents.
                # Without this fsync, a power loss after replace() can lose
                # the rename even though the temporary file itself was synced.
                directory_fd = os.open(
                    str(parent),
                    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
                )
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise BacktestError(f"写入回测检查点失败：{target}: {exc}") from exc
        return target

    @staticmethod
    def load(path: str | os.PathLike) -> dict:
        target = Path(path).expanduser()
        try:
            with target.open("r", encoding="utf-8") as stream:
                state = json.load(stream)
        except (OSError, json.JSONDecodeError) as exc:
            raise BacktestError(f"读取回测检查点失败：{target}: {exc}") from exc
        if not isinstance(state, dict):
            raise BacktestError("回测检查点根节点必须是 JSON 对象")
        return state


def _assert_cash(portfolio, ledger, tolerance=0.05):
    diff = float(portfolio.cash) - sum(ledger.cash_snapshot().values())
    if abs(diff) > tolerance:
        raise BacktestError(f"检查点现金账本不一致：差额 {diff:.6f}")


def _assert_receivables(portfolio, ledger, tolerance=0.05):
    physical = float(portfolio.total_dividend_receivables)
    virtual = float(ledger.total_dividend_receivables())
    if abs(physical - virtual) > tolerance:
        raise BacktestError(
            f"检查点股利应收账本不一致：{physical:.6f} != {virtual:.6f}"
        )
    physical_rows = portfolio.dividend_receivables
    virtual_rows = ledger.dividend_receivables_by_event
    if set(physical_rows) != set(virtual_rows):
        raise BacktestError("检查点股利应收事件账本不一致")
    for event_id, row in physical_rows.items():
        expected_pay_date = date.fromisoformat(str(row["pay_date"]))
        if ledger.dividend_receivable_pay_dates.get(event_id) != expected_pay_date:
            raise BacktestError("检查点股利应收派息日期账本不一致")
        physical_amount = float(row["amount"])
        virtual_amount = sum(float(value) for value in virtual_rows[event_id].values())
        if abs(physical_amount - virtual_amount) > tolerance:
            raise BacktestError(
                f"检查点股利应收事件金额不一致：{event_id} "
                f"{physical_amount:.6f} != {virtual_amount:.6f}"
            )


def _assert_positions(portfolio, ledger, tolerance=0.05):
    physical = portfolio.positions
    virtual = {}
    for row in ledger.snapshot():
        item = virtual.setdefault(row["code"], {"quantity": 0, "sellable": 0, "cost": 0.0})
        item["quantity"] += int(row["quantity"])
        item["sellable"] += int(row["sellable_quantity"])
        item["cost"] += float(row["cost_basis"])
    for code in set(physical) | set(virtual):
        pos = physical.get(code)
        row = virtual.get(code, {"quantity": 0, "sellable": 0, "cost": 0.0})
        qty = (pos.quantity + pos.pending_bonus_quantity) if pos else 0
        sellable = pos.sellable_quantity if pos else 0
        cost = pos.average_cost * qty if pos else 0.0
        if qty != row["quantity"] or sellable != row["sellable"] or abs(cost-row["cost"]) > tolerance:
            raise BacktestError(f"检查点持仓账本不一致：{code}")
