"""CLI for refreshing historical daily price-limit snapshots."""
import argparse
import json
import sys
from datetime import date

from ashare.data.baostock_price_limit_provider import (
    fetch_and_store_baostock_daily_price_limits,
)
from ashare.data.tushare_price_limit_provider import (
    fetch_and_store_daily_price_limits,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description="刷新指定交易日的历史涨跌停价格")
    parser.add_argument("--trade-date", required=True, help="YYYY-MM-DD")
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
        return 0
    except Exception as exc:
        print(
            f"刷新失败（{type(exc).__name__}）；详细错误已隐藏。",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
