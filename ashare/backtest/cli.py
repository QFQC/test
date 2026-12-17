"""Command line interface for the A-share backtest service."""
from __future__ import annotations
import argparse
import os
import json
import sys
from .service import run_backtest_service


def build_parser():
    parser = argparse.ArgumentParser(prog="ashare-backtest", description="运行 A 股历史策略回测（历史行情数据库只读）")
    parser.add_argument("--config", default="config/backtest.example.yaml")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--strategy")
    parser.add_argument("--output")
    parser.add_argument("--cash", type=float)
    parser.add_argument("--codes", help="逗号分隔的行情代码")
    parser.add_argument("--allow-adjusted-execution", action="store_true")
    parser.add_argument("--checkpoint", help="交易日完成后原子保存检查点")
    parser.add_argument("--resume-from", help="从指定检查点续跑（输入数据必须完全一致）")
    parser.add_argument("--checkpoint-every", type=int, default=1, help="每 N 个交易日保存一次检查点")
    parser.add_argument("--run-id", help="检查点任务标识；续跑时需保持一致")
    parser.add_argument("--task-store", default=os.getenv("STOCK1_TASK_STORE_DIR"), help="JSON 任务注册目录；默认读取 STOCK1_TASK_STORE_DIR")
    parser.add_argument("--experiment-id", help="将本次回测归入指定实验")
    parser.add_argument("--tags", help="逗号分隔的任务标签")
    parser.add_argument("--notes", default="", help="任务备注")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    overrides = {}
    for arg, key in (("start_date", "start_date"), ("end_date", "end_date"), ("strategy", "strategy_name")):
        value = getattr(args, arg)
        if value is not None:
            overrides[key] = value
    if args.cash is not None:
        overrides["initial_cash"] = args.cash
    if args.codes is not None:
        codes = [x.strip() for x in args.codes.split(",") if x.strip()]
        if not codes:
            parser.error("--codes 未提供有效代码")
        overrides["codes"] = codes
    if args.allow_adjusted_execution:
        overrides["allow_adjusted_execution"] = True
    tags = [x.strip() for x in (args.tags or "").split(",") if x.strip()]
    try:
        result = run_backtest_service(
            config_path=args.config, overrides=overrides, output_dir=args.output,
            checkpoint_path=args.checkpoint, resume_from=args.resume_from,
            checkpoint_every=args.checkpoint_every, run_id=args.run_id,
            task_store_dir=args.task_store, experiment_id=args.experiment_id,
            tags=tags, notes=args.notes,
        )
    except Exception as exc:
        print(f"回测失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    summary = {
        "run_id": result.metadata.get("run_id"),
        "input_fingerprint": result.metadata.get("input_fingerprint"),
        "strategy_name": result.strategy_name,
        "start_date": result.start_date.isoformat(),
        "end_date": result.end_date.isoformat(),
        "initial_cash": result.initial_cash,
        "final_equity": result.final_equity,
        "total_return": result.total_return,
        "annualized_return": result.annualized_return,
        "max_drawdown": result.max_drawdown,
        "sharpe_ratio": result.sharpe_ratio,
        "win_rate": result.win_rate,
        "profit_loss_ratio": result.profit_loss_ratio,
        "warnings": result.warnings,
        "report_directory": result.metadata.get("report_directory"),
        "task_store_directory": result.metadata.get("task_store_directory"),
        "experiment_id": result.metadata.get("experiment_id"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
