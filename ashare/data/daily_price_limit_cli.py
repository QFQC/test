"""CLI for refreshing one day or backfilling historical price-limit snapshots."""
import argparse
import json
import sys
from datetime import date

from ashare.data.baostock_price_limit_provider import (
    fetch_and_store_baostock_daily_price_limits,
    refresh_baostock_daily_price_limits,
)
from ashare.data.tushare_price_limit_provider import (
    fetch_and_store_daily_price_limits,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description="刷新指定交易日或回填历史涨跌停价格")
    parser.add_argument("--trade-date", help="单日 YYYY-MM-DD")
    parser.add_argument("--start-date", help="历史回填开始日期 YYYY-MM-DD")
    parser.add_argument("--end-date", help="历史回填结束日期 YYYY-MM-DD")
    parser.add_argument(
        "--bar-source", default="baostock",
        help="未复权日线来源，默认 baostock",
    )
    parser.add_argument(
        "--limit-provider", choices=("baostock", "tushare"),
        default="baostock",
        help="涨跌停数据来源；默认免费 Baostock + 历史规则引擎",
    )
    args = parser.parse_args(argv)
    try:
        has_range = args.start_date is not None or args.end_date is not None
        if args.trade_date and has_range:
            raise ValueError("--trade-date 不能与 --start-date/--end-date 同时使用")
        if has_range:
            if not args.start_date or not args.end_date:
                raise ValueError("历史回填必须同时指定 --start-date 和 --end-date")
            start = date.fromisoformat(args.start_date)
            end = date.fromisoformat(args.end_date)
            if start.isoformat() != args.start_date or end.isoformat() != args.end_date:
                raise ValueError("日期必须使用 YYYY-MM-DD")
            if start > end:
                raise ValueError("--start-date 不能晚于 --end-date")
            if args.limit_provider != "baostock" or args.bar_source != "baostock":
                raise ValueError("历史日期范围回填目前使用免费 Baostock 行情和规则引擎")
            result = refresh_baostock_daily_price_limits(start, end)
        else:
            if not args.trade_date:
                raise ValueError("必须指定 --trade-date，或同时指定 --start-date 和 --end-date")
            day = date.fromisoformat(args.trade_date)
            if day.isoformat() != args.trade_date:
                raise ValueError("trade-date 必须使用 YYYY-MM-DD")
            if args.limit_provider == "baostock":
                if args.bar_source != "baostock":
                    raise ValueError(
                        "Baostock 规则引擎必须与 Baostock 未复权日线配套使用"
                    )
                result = fetch_and_store_baostock_daily_price_limits(day)
            else:
                result = fetch_and_store_daily_price_limits(
                    day, bar_source=args.bar_source,
                )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 1 if result.get("failed_count", 0) else 0
    except Exception as exc:
        print(
            f"刷新失败（{type(exc).__name__}）；详细错误已隐藏。",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
