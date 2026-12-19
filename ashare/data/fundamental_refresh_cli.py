"""Explicit CLI for loading one stock's published financial indicators."""
from __future__ import annotations

import argparse
from datetime import date

from ashare.data.tushare_fundamental_provider import refresh_stock_financial_indicators


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh Tushare financial indicators for one A-share stock.")
    parser.add_argument("--code", required=True, help="Internal code, e.g. sh600000 or 600000")
    parser.add_argument("--start-date", required=True, type=date.fromisoformat, help="Announcement date lower bound YYYY-MM-DD")
    parser.add_argument("--end-date", required=True, type=date.fromisoformat, help="Announcement date upper bound YYYY-MM-DD")
    args = parser.parse_args()
    result = refresh_stock_financial_indicators(args.code, args.start_date, args.end_date)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
