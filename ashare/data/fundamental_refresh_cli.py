"""Refresh A-share quarterly financial indicators from free Baostock by default."""
from __future__ import annotations

import argparse
from datetime import date

from ashare.data.baostock_fundamental_provider import (
    refresh_market_baostock_financial_indicators,
    refresh_stock_baostock_financial_indicators,
)
from ashare.data.tushare_fundamental_provider import refresh_stock_financial_indicators


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Refresh A-share financial indicators; Baostock is free and requires no token."
    )
    parser.add_argument("--scope", choices=("all", "one"), default="all",
                        help="all listed stocks (default) or one stock")
    parser.add_argument("--code", help="Required for --scope one; e.g. sh600000")
    parser.add_argument("--start-date", required=True, type=date.fromisoformat,
                        help="Announcement date lower bound YYYY-MM-DD; used on first full load")
    parser.add_argument("--end-date", required=True, type=date.fromisoformat,
                        help="Announcement date upper bound YYYY-MM-DD")
    parser.add_argument("--provider", choices=("baostock", "tushare"), default="baostock")
    parser.add_argument("--full", action="store_true",
                        help="Disable incremental overlap and re-fetch the requested full date range")
    args = parser.parse_args(argv)

    if args.scope == "one" and not args.code:
        parser.error("--scope one requires --code")
    if args.scope == "all" and args.provider != "baostock":
        parser.error("market-wide refresh currently supports the free Baostock provider only")
    if args.scope == "all":
        result = refresh_market_baostock_financial_indicators(
            args.start_date, args.end_date, incremental=not args.full,
        )
    elif args.provider == "baostock":
        result = refresh_stock_baostock_financial_indicators(
            args.code, args.start_date, args.end_date,
        )
    else:
        result = refresh_stock_financial_indicators(
            args.code, args.start_date, args.end_date,
        )
    print(result)
    return 1 if result.get("failed_count", 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
