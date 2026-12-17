"""Backfill point-in-time all-market valuation snapshots by trading date."""
from __future__ import annotations

import argparse
import json
import time
from datetime import date, datetime

from ashare.data.baostock_provider import BaostockProvider
from ashare.data.valuation_snapshot_service import sync_daily_valuation_snapshot
from ashare.database import SessionLocal, TradeCalendar
from sqlalchemy import func


def _parse_date(value: str, field_name: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须使用 YYYY-MM-DD 格式") from exc


def plan_valuation_snapshot_backfill(
    start_date: date | str,
    end_date: date | str,
) -> list[date]:
    """Return open CN trading dates from the persisted exchange calendar."""
    start = _parse_date(start_date, "start_date") if isinstance(start_date, str) else start_date
    end = _parse_date(end_date, "end_date") if isinstance(end_date, str) else end_date
    if not isinstance(start, date) or not isinstance(end, date):
        raise TypeError("start_date 和 end_date 必须是 date 或 YYYY-MM-DD")
    if start > end:
        raise ValueError("start_date 不能晚于 end_date")

    session = SessionLocal()
    try:
        dates = session.query(TradeCalendar.trade_date).filter(
            func.lower(TradeCalendar.market) == "cn",
            TradeCalendar.is_open == 1,
            TradeCalendar.trade_date >= start,
            TradeCalendar.trade_date <= end,
        ).order_by(TradeCalendar.trade_date.asc()).all()
        result = [row[0] for row in dates]
    finally:
        session.close()

    if not result:
        raise ValueError(
            "指定区间内没有已登记的 CN 交易日；请先同步交易日历"
        )
    return result


def run_valuation_snapshot_backfill(
    start_date: date | str,
    end_date: date | str,
    *,
    delay_seconds: float = 0.5,
    progress_callback=None,
) -> dict:
    """Fetch and upsert one full-market valuation snapshot per open trading day.

    Each date is committed independently. If interrupted, rerun the same range:
    upserts are idempotent and already fetched dates are safely refreshed.
    """
    if not 0.1 <= delay_seconds <= 10:
        raise ValueError("delay_seconds 必须在 0.1 到 10 秒之间")
    dates = plan_valuation_snapshot_backfill(start_date, end_date)
    completed = []
    failed = []

    with BaostockProvider() as provider:
        for index, trade_date in enumerate(dates, start=1):
            try:
                frame = provider.get_daily_market_snapshot(trade_date)
                result = sync_daily_valuation_snapshot(frame, trade_date)
                completed.append({
                    "trade_date": trade_date.isoformat(),
                    **result,
                })
            except Exception as exc:
                failed.append({
                    "trade_date": trade_date.isoformat(),
                    "error": f"{type(exc).__name__}: {exc}",
                })
            if progress_callback is not None:
                progress_callback({
                    "index": index,
                    "total": len(dates),
                    "trade_date": trade_date.isoformat(),
                    "status": "completed" if completed and completed[-1]["trade_date"] == trade_date.isoformat() else "failed",
                })
            if index < len(dates):
                time.sleep(delay_seconds)

    return {
        "start_date": dates[0].isoformat(),
        "end_date": dates[-1].isoformat(),
        "planned_days": len(dates),
        "completed_days": len(completed),
        "failed_days": len(failed),
        "completed": completed,
        "failed": failed,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="按交易日补齐 Baostock 全市场点时估值与 ST 快照"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser("plan", help="只读查看待处理交易日")
    plan_parser.add_argument("--start-date", required=True)
    plan_parser.add_argument("--end-date", required=True)

    run_parser = subparsers.add_parser("run", help="逐交易日采集并写入估值快照")
    run_parser.add_argument("--start-date", required=True)
    run_parser.add_argument("--end-date", required=True)
    run_parser.add_argument("--delay-seconds", type=float, default=0.5)

    args = parser.parse_args(argv)
    if args.command == "plan":
        dates = plan_valuation_snapshot_backfill(
            args.start_date, args.end_date
        )
        result = {
            "planned_days": len(dates),
            "start_date": dates[0].isoformat(),
            "end_date": dates[-1].isoformat(),
            "trade_dates": [item.isoformat() for item in dates],
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    result = run_valuation_snapshot_backfill(
        args.start_date,
        args.end_date,
        delay_seconds=args.delay_seconds,
        progress_callback=lambda item: print(
            json.dumps(item, ensure_ascii=False), flush=True
        ),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["failed_days"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
