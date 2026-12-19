"""Command line entry point for market refresh parent tasks."""
import argparse
import json
import sys

from ashare.data.market_refresh_service import (
    create_market_refresh,
    get_market_refresh_detail,
    resume_market_refresh,
    run_market_refresh,
)


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="A股市场数据刷新父任务"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="创建并执行刷新父任务")
    create.add_argument("--scope", choices=("all", "pool", "codes"), default="all")
    create.add_argument("--pool-id", type=int)
    create.add_argument("--codes", nargs="*")
    create.add_argument("--mode", choices=("incremental", "history"), default="incremental")
    create.add_argument("--start-date")
    create.add_argument("--end-date")
    create.add_argument("--calendar-start-date", default="2020-01-01")
    create.add_argument("--calendar-end-date")
    create.add_argument(
        "--include-current-trade-day", action="store_true",
        help="将最新可用交易日纳入增量刷新（仅 incremental 模式）",
    )
    create.add_argument("--include-inactive", action="store_true")

    resume = sub.add_parser("resume", help="恢复父任务并核对、续跑原有日线子任务")
    resume.add_argument("task_id", type=int)

    detail = sub.add_parser("detail", help="查看父任务状态和事件")
    detail.add_argument("task_id", type=int)

    args = parser.parse_args(argv)

    try:
        if args.command == "create":
            options = {
                "scope": args.scope,
                "mode": args.mode,
                "start_date": args.start_date,
                "end_date": args.end_date,
                "calendar_start_date": args.calendar_start_date,
                "active_only": not args.include_inactive,
                "include_current_trade_day": args.include_current_trade_day,
            }
            # The service validates key presence, not just values. Omit
            # scope-specific options entirely when they were not supplied.
            if args.pool_id is not None:
                options["pool_id"] = args.pool_id
            if args.codes is not None:
                options["codes"] = args.codes
            if args.calendar_end_date:
                options["calendar_end_date"] = args.calendar_end_date
            created = create_market_refresh(options)
            _print(created)
            result = run_market_refresh(
                created["task_id"],
                created["worker_id"],
                created["lease_version"],
            )
            _print(result)
            return 0

        if args.command == "resume":
            _print(resume_market_refresh(args.task_id))
            return 0

        if args.command == "detail":
            result = get_market_refresh_detail(args.task_id)
            if result is None:
                print("父任务不存在", file=sys.stderr)
                return 2
            _print(result)
            return 0

    except Exception as exc:
        # Provider/driver exceptions may contain SQL, credentials, response
        # bodies or absolute storage paths. CLI output is often redirected to
        # persistent nohup logs, so expose only the exception class here.
        print(
            f"执行失败（{type(exc).__name__}）；详细错误信息已隐藏。",
            file=sys.stderr,
        )
        return 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
