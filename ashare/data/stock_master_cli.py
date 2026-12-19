"""Refresh the security master from Baostock."""
import argparse
import json
import sys

from ashare.data.stock_service import refresh_stock_basic


def main(argv=None):
    parser = argparse.ArgumentParser(description="刷新 A 股证券主数据和行业分类")
    parser.add_argument("command", choices=("refresh",))
    args = parser.parse_args(argv)
    try:
        from ashare.source_manager import register_default_sources

        # A fresh MySQL schema has no source registry rows; enable Baostock
        # before the first historical market refresh is run.
        register_default_sources()
        result = refresh_stock_basic()
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except Exception as exc:
        print(
            f"证券主数据刷新失败（{type(exc).__name__}）；详细错误已隐藏。",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
