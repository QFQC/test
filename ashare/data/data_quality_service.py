import json
import math
from datetime import date, datetime

import pandas as pd
from sqlalchemy import select, tuple_

from ashare.database import (
    DataQuality,
    DailyBar,
    get_session,
    now_shanghai_naive,
)


REQUIRED_COLUMNS = {
    "code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "source",
    "adjust_type",
}

PRICE_COLUMNS = ("open", "high", "low", "close")
NUMERIC_COLUMNS = (
    "open", "high", "low", "close", "volume", "amount"
)


def _parse_trade_date(value):
    """Parse a date without silently accepting a malformed trailing suffix."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise TypeError("trade_date 必须是日期、日期时间或 ISO 字符串")

    text = value.strip()
    if not text:
        raise ValueError("trade_date 不能为空")

    try:
        return date.fromisoformat(text)
    except ValueError:
        # Provider exports may include an ISO timestamp. Parse the complete
        # value rather than slicing its first ten characters, which would
        # incorrectly accept values such as "2026-12-16garbage".
        try:
            return datetime.fromisoformat(text).date()
        except ValueError as exc:
            raise ValueError("trade_date 必须是有效 ISO 日期或日期时间") from exc


def _text_value(value):
    """Return a trimmed identifier, treating pandas/NumPy nulls as empty."""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _finite_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None

    if not math.isfinite(number):
        return None

    return number


def _check_one_row(row, duplicate=False):
    issues = []

    code = _text_value(row.get("code", ""))
    source = _text_value(row.get("source", ""))
    adjust_type = _text_value(row.get("adjust_type", ""))

    if not code:
        issues.append("股票代码为空")
    if not source:
        issues.append("数据源为空")
    if not adjust_type:
        issues.append("复权类型为空")

    values = {}
    for column in NUMERIC_COLUMNS:
        value = _finite_number(row.get(column))
        values[column] = value
        if value is None:
            issues.append(f"{column} 缺失或不是有效有限数值")

    if all(values.get(column) is not None for column in PRICE_COLUMNS):
        open_price = values["open"]
        high = values["high"]
        low = values["low"]
        close = values["close"]

        if min(open_price, high, low, close) <= 0:
            issues.append("OHLC 价格必须大于 0")

        if high < max(open_price, low, close):
            issues.append("最高价低于开盘价、最低价或收盘价")
        if low > min(open_price, high, close):
            issues.append("最低价高于开盘价、最高价或收盘价")

    for column in ("volume", "amount"):
        value = values.get(column)
        if value is not None and value < 0:
            issues.append(f"{column} 不能为负数")

    optional_values = {}
    for column in ("preclose", "turn", "pct_chg", "tradestatus"):
        if column not in row:
            continue
        raw_value = row.get(column)
        if raw_value is None or (
            isinstance(raw_value, str) and not raw_value.strip()
        ):
            continue
        try:
            if pd.isna(raw_value):
                continue
        except (TypeError, ValueError):
            pass
        parsed_value = _finite_number(raw_value)
        if parsed_value is None:
            issues.append(f"{column} 不是有效有限数值")
        else:
            optional_values[column] = parsed_value
    for column in ("preclose", "turn"):
        value = optional_values.get(column)
        if value is not None and value < 0:
            issues.append(f"{column} 不能为负数")
    trading_status = optional_values.get("tradestatus")
    if trading_status is not None:
        if trading_status not in (0, 1):
            issues.append("tradestatus 仅允许 0 或 1")
        elif trading_status == 0:
            if (values.get("volume") or 0) > 0 or (values.get("amount") or 0) > 0:
                issues.append("停牌日成交量和成交额必须为 0")
            preclose = optional_values.get("preclose")
            if preclose is not None and all(
                values.get(column) is not None
                for column in PRICE_COLUMNS
            ):
                if any(
                    abs(values[column] - preclose) > 1e-6
                    for column in PRICE_COLUMNS
                ):
                    issues.append("停牌日 OHLC 应与前收盘价一致")

    if duplicate:
        issues.append("股票代码与交易日期存在重复记录")

    return {
        "quality_status": "failed" if issues else "passed",
        "issues": issues,
        "values": values,
    }


def check_daily_bars(
    data,
    persist=True,
    session=None,
    before_persist=None,
):
    """
    检查日线行情数据。

    检查项目：
    - 必需字段
    - 空值和无穷值
    - 重复股票/日期
    - OHLC 价格关系
    - 价格正数约束
    - 成交量、成交额非负
    - 前收盘价、换手率非负
    - 停牌状态与成交量/成交额一致性

    不修改 daily_bars 原始行情数据。
    """

    if data is None:
        raise ValueError("行情数据不能为 None")

    if not isinstance(data, pd.DataFrame):
        data = pd.DataFrame(data)

    if data.empty:
        return {
            "total": 0,
            "passed": 0,
            "failed": 0,
            "results": [],
        }

    missing = REQUIRED_COLUMNS - set(data.columns)
    if missing:
        raise ValueError(
            f"行情数据缺少必需字段：{sorted(missing)}"
        )

    frame = data.copy()

    date_keys = []
    for value in frame["trade_date"]:
        try:
            date_keys.append(
                _parse_trade_date(value)
                if pd.notna(value) else None
            )
        except (TypeError, ValueError):
            date_keys.append(None)

    duplicate_keys = set()
    seen_keys = set()

    for position, (_, row) in enumerate(frame.iterrows()):
        trade_date = date_keys[position]
        if trade_date is None:
            continue

        key = (
            _text_value(row.get("code", "")),
            trade_date,
            _text_value(row.get("source", "")),
            _text_value(row.get("adjust_type", "")),
        )
        if key in seen_keys:
            duplicate_keys.add(key)
        seen_keys.add(key)

    results = []
    for position, (index, row) in enumerate(frame.iterrows()):
        item = row.to_dict()
        trade_date = date_keys[position]

        if trade_date is None:
            results.append({
                "index": index,
                "code": _text_value(row.get("code", "")),
                "trade_date": None,
                "quality_status": "failed",
                "issues": ["交易日期格式无效"],
                "persisted": False,
            })
            continue

        duplicate_key = (
            str(row.get("code", "")).strip(),
            trade_date,
            str(row.get("source", "")).strip(),
            str(row.get("adjust_type", "")).strip(),
        )

        check = _check_one_row(
            item,
            duplicate=duplicate_key in duplicate_keys,
        )

        result = {
            "index": index,
            "code": _text_value(row["code"]),
            "trade_date": trade_date,
            "source": _text_value(row["source"]),
            "adjust_type": _text_value(row["adjust_type"]),
            "quality_status": check["quality_status"],
            "issues": check["issues"],
            "persisted": False,
        }
        results.append(result)

    if persist:
        own_session = session is None
        if own_session:
            session = get_session()

        try:
            def save_results():
                if before_persist is not None:
                    before_persist()
                checked_at = now_shanghai_naive()
                persistable = []
                for result in results:
                    if result["trade_date"] is None:
                        continue
                    if not result["code"] or not result["source"]:
                        continue
                    if not result["adjust_type"]:
                        continue
                    key_tuple = (
                        result["code"],
                        result["trade_date"],
                        result["source"],
                        result["adjust_type"],
                    )
                    persistable.append((result, key_tuple))

                # Re-read current bars inside the audit write transaction.
                # Otherwise a delayed quality worker could mark an older batch
                # as passed after a concurrent refresh has replaced its bars.
                unique_keys = list(dict.fromkeys(
                    key for _, key in persistable
                ))
                current_bars = {}
                lookup_chunk_size = 200
                for offset in range(0, len(unique_keys), lookup_chunk_size):
                    key_chunk = unique_keys[offset:offset + lookup_chunk_size]
                    current_rows = session.scalars(
                        select(DailyBar).where(
                            tuple_(
                                DailyBar.code,
                                DailyBar.trade_date,
                                DailyBar.source,
                                DailyBar.adjust_type,
                            ).in_(key_chunk)
                        )
                    ).all()
                    for bar in current_rows:
                        identity = (
                            bar.code, bar.trade_date, bar.source, bar.adjust_type
                        )
                        current_bars[identity] = bar

                snapshot_by_key = {}
                comparable_columns = [
                    column for column in (
                        *NUMERIC_COLUMNS, "preclose", "turn", "pct_chg",
                        "tradestatus",
                    ) if column in frame.columns
                ]
                for position, (_, row) in enumerate(frame.iterrows()):
                    trade_day = date_keys[position]
                    if trade_day is None:
                        continue
                    identity = (
                        _text_value(row.get("code", "")),
                        trade_day,
                        _text_value(row.get("source", "")),
                        _text_value(row.get("adjust_type", "")),
                    )
                    snapshot_by_key.setdefault(identity, {
                        column: _finite_number(row.get(column))
                        for column in comparable_columns
                    })

                stale_keys = set()
                for identity, bar in current_bars.items():
                    snapshot = snapshot_by_key.get(identity)
                    if snapshot is None:
                        continue
                    for column, expected in snapshot.items():
                        actual = _finite_number(getattr(bar, column, None))
                        if expected is None or actual is None:
                            if expected is not None or actual is not None:
                                stale_keys.add(identity)
                                break
                        elif not math.isclose(
                            expected, actual, rel_tol=1e-12, abs_tol=1e-12
                        ):
                            stale_keys.add(identity)
                            break

                # Resolve existing audit identities in bounded tuple-IN chunks.
                existing_by_key = {}
                for offset in range(0, len(unique_keys), lookup_chunk_size):
                    key_chunk = unique_keys[offset:offset + lookup_chunk_size]
                    existing_rows = session.scalars(
                        select(DataQuality).where(
                            tuple_(
                                DataQuality.code,
                                DataQuality.trade_date,
                                DataQuality.source,
                                DataQuality.adjust_type,
                            ).in_(key_chunk)
                        )
                        .order_by(DataQuality.id.asc())
                    ).all()
                    for record in existing_rows:
                        identity = (
                            record.code,
                            record.trade_date,
                            record.source,
                            record.adjust_type,
                        )
                        existing_by_key.setdefault(identity, record)

                for result, key_tuple in persistable:
                    if key_tuple in stale_keys:
                        result["quality_status"] = "pending"
                        result["issues"] = [
                            "行情在质量检查期间发生变化，请重新审计"
                        ]
                        continue
                    key = {
                        "code": key_tuple[0],
                        "trade_date": key_tuple[1],
                        "source": key_tuple[2],
                        "adjust_type": key_tuple[3],
                    }
                    checks = {
                        "required_fields": True,
                        "numeric_fields": True,
                        "ohlc_relationship": True,
                        "non_negative_volume_amount": True,
                        "duplicate_identity": True,
                    }

                    if result["issues"]:
                        for issue in result["issues"]:
                            if "重复记录" in issue:
                                checks["duplicate_identity"] = False
                            elif "缺失" in issue or "不是有效" in issue:
                                checks["numeric_fields"] = False
                            elif "OHLC" in issue or "价格" in issue:
                                checks["ohlc_relationship"] = False
                            elif "成交量" in issue or "成交额" in issue:
                                checks["non_negative_volume_amount"] = False
                            else:
                                checks["required_fields"] = False

                    values = {
                        **key,
                        "quality_status": result["quality_status"],
                        "checks_json": json.dumps(
                            checks, ensure_ascii=False
                        ),
                        "issues_json": json.dumps(
                            result["issues"], ensure_ascii=False
                        ),
                        "checked_at": checked_at,
                    }

                    existing = existing_by_key.get(key_tuple)
                    if existing is None:
                        session.add(DataQuality(**values))
                    else:
                        for field, value in values.items():
                            setattr(existing, field, value)

                    result["persisted"] = True

            if own_session:
                with session.begin():
                    save_results()
            else:
                save_results()
        finally:
            if own_session:
                session.close()

    passed = sum(
        result["quality_status"] == "passed"
        for result in results
    )

    return {
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "results": results,
    }

def summarize_data_quality(
    session,
    *,
    start_date,
    end_date,
    source=None,
    adjust_type=None,
    issue_limit=5000,
):
    """Summarize persisted quality results with bounded issue-detail scanning.

    Aggregate status counts cover the full filtered date range. Issue rankings
    are derived from at most issue_limit most recently checked records and
    report truncation explicitly, avoiding unbounded memory use.
    """
    from sqlalchemy import func

    if start_date > end_date:
        raise ValueError("start_date must not be later than end_date")
    if (
        isinstance(issue_limit, bool)
        or not isinstance(issue_limit, int)
        or not 1 <= issue_limit <= 10000
    ):
        raise ValueError("issue_limit must be between 1 and 10000")

    if source is not None:
        if not isinstance(source, str):
            raise ValueError("source must be a string")
        source = source.strip()
        if not source or len(source) > 30:
            raise ValueError("source must contain 1 to 30 characters")
    if adjust_type is not None:
        if not isinstance(adjust_type, str):
            raise ValueError("adjust_type must be a string")
        adjust_type = adjust_type.strip()
        if adjust_type not in ("qfq", "hfq", "none"):
            raise ValueError("adjust_type must be qfq, hfq or none")

    query = session.query(DataQuality).filter(
        DataQuality.trade_date >= start_date,
        DataQuality.trade_date <= end_date,
    )
    if source:
        query = query.filter(DataQuality.source == source)
    if adjust_type:
        query = query.filter(DataQuality.adjust_type == adjust_type)

    status_rows = query.with_entities(
        DataQuality.quality_status,
        func.count(DataQuality.id),
    ).group_by(DataQuality.quality_status).all()
    status_counts = {str(status): int(count) for status, count in status_rows}
    total_records = sum(status_counts.values())
    passed_records = status_counts.get("passed", 0)
    failed_records = status_counts.get("failed", 0)

    sampled_rows = (
        query.order_by(
            DataQuality.checked_at.desc(),
            DataQuality.id.desc(),
        )
        .limit(issue_limit + 1)
        .all()
    )
    issue_scan_truncated = len(sampled_rows) > issue_limit
    sampled_rows = sampled_rows[:issue_limit]

    issue_counts = {}
    records_with_issues = 0
    malformed_issue_records = 0
    for record in sampled_rows:
        try:
            parsed = json.loads(record.issues_json) if record.issues_json else []
        except (TypeError, json.JSONDecodeError):
            malformed_issue_records += 1
            continue
        if not isinstance(parsed, list):
            malformed_issue_records += 1
            continue
        normalized_issues = {
            item.strip()
            for item in parsed
            if isinstance(item, str) and item.strip()
        }
        if normalized_issues:
            records_with_issues += 1
        for issue in normalized_issues:
            issue_counts[issue] = issue_counts.get(issue, 0) + 1

    ranked_issues = [
        {"issue": issue, "records": count}
        for issue, count in sorted(
            issue_counts.items(),
            key=lambda item: (-item[1], item[0]),
        )[:20]
    ]

    return {
        "period": {
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        },
        "filters": {"source": source, "adjust_type": adjust_type},
        "total_records": total_records,
        "status_counts": dict(sorted(status_counts.items())),
        "passed_records": passed_records,
        "failed_records": failed_records,
        "other_status_records": total_records - passed_records - failed_records,
        "pass_rate": passed_records / total_records if total_records else None,
        "failure_rate": failed_records / total_records if total_records else None,
        "issue_scan": {
            "limit": issue_limit,
            "scanned_records": len(sampled_rows),
            "truncated": issue_scan_truncated,
            "records_with_issues": records_with_issues,
            "malformed_issue_records": malformed_issue_records,
        },
        "top_issues": ranked_issues,
    }
