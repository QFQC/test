"""Inspect and compare file-based backtest task records."""
from __future__ import annotations
import argparse
import json
import sys
from .run_registry import BacktestRunRegistry


def build_parser():
    parser = argparse.ArgumentParser(prog="ashare-backtest-manage", description="查看和比较回测任务/实验记录")
    parser.add_argument("--store", required=True, help="与回测 --task-store 相同的注册目录")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="列出回测任务")
    listing.add_argument("--experiment-id")
    listing.add_argument("--status", choices=("running", "completed", "failed", "cancelled"))
    listing.add_argument("--tags", help="逗号分隔；要求同时包含全部标签")
    show = sub.add_parser("show", help="显示单个任务详情")
    show.add_argument("run_id")
    compare = sub.add_parser("compare", help="比较 2-50 个任务")
    compare.add_argument("run_ids", nargs="+")
    sub.add_parser("experiments", help="列出实验")
    audit = sub.add_parser("audit", help="只读检查任务/实验/优化批次记录一致性")
    audit.add_argument("--strict", action="store_true",
                       help="严格模式：存在 warning 或 error 时返回非零退出码")
    batches = sub.add_parser("optimization-batches", help="列出参数优化批次")
    batches.add_argument("--experiment-id")
    opt_show = sub.add_parser("optimization-show", help="显示参数优化批次详情")
    opt_show.add_argument("batch_id")
    versions = sub.add_parser("versions", help="显示任务的策略代码/参数/数据版本")
    versions.add_argument("run_id")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    registry = BacktestRunRegistry(args.store)
    try:
        if args.command == "list":
            tags = [x.strip() for x in (args.tags or "").split(",") if x.strip()]
            result = registry.list_runs(experiment_id=args.experiment_id, status=args.status, tags=tags)
        elif args.command == "show":
            result = registry.get_run(args.run_id)
        elif args.command == "compare":
            result = registry.compare_runs(args.run_ids)
        elif args.command == "optimization-batches":
            result = registry.list_optimization_batches(experiment_id=args.experiment_id)
        elif args.command == "optimization-show":
            result = registry.get_optimization_batch(args.batch_id)
        elif args.command == "versions":
            result = registry.get_run_versions(args.run_id)
        elif args.command == "audit":
            result = registry.audit_registry(strict=args.strict)
        else:
            result = registry.list_experiments()
    except Exception as exc:
        print(f"任务管理失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "audit" and args.strict and not result.get("strict_ok", False):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
