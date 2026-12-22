"""CLI to refresh Tushare Pro daily money-flow data for explicit securities."""
from __future__ import annotations

import argparse
from datetime import date

from ashare.data.tushare_money_flow_provider import refresh_stock_money_flow


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期必须为 YYYY-MM-DD") from exc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="采集 Tushare Pro 个股资金流数据")
    parser.add_argument("--code", required=True, help="证券代码，例如 sh600000 或 600000")
    parser.add_argument("--start-date", required=True, type=_date)
    parser.add_argument("--end-date", required=True, type=_date)
    args = parser.parse_args(argv)
    if args.start_date > args.end_date:
        parser.error("--start-date 不能晚于 --end-date")
    result = refresh_stock_money_flow(args.code, args.start_date, args.end_date)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
