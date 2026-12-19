"""CLI for grid search, holdout testing and walk-forward validation."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from ashare.backtest.config_loader import load_backtest_config
from ashare.backtest.optimization import (
    optimize_parameters, optimize_with_holdout, walk_forward_validation,
)
from ashare.backtest.optimization_report import export_optimization_report
from ashare.backtest.optimization_service import run_registered_optimization


def build_parser():
    parser = argparse.ArgumentParser(
        prog="ashare-backtest-optimize",
        description="A 股策略参数网格优化、样本外验证与 Walk-forward 评估",
    )
    parser.add_argument("--config", default="config/backtest.example.yaml")
    parser.add_argument("--search-space", required=True, help="JSON 文件，格式为参数名到候选值数组的 mapping")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--strategy")
    parser.add_argument("--objective", default="sharpe_ratio")
    parser.add_argument("--max-combinations", type=int, default=100)
    parser.add_argument("--min-closed-trades", type=int, default=0)
    parser.add_argument("--checkpoint-every", type=int, default=5, help="每个 trial 每隔 N 个交易日保存一次引擎检查点")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--train-end", help="样本内结束日期；其后至 end-date 为样本外")
    mode.add_argument("--walk-forward", action="store_true")
    parser.add_argument("--train-window-days", type=int, default=504)
    parser.add_argument("--test-window-days", type=int, default=63)
    parser.add_argument("--step-days", type=int)
    parser.add_argument("--output", help="优化报告输出目录")
    parser.add_argument("--task-store", default=os.getenv("STOCK1_TASK_STORE_DIR"), help="JSON 实验/任务注册目录；默认读取 STOCK1_TASK_STORE_DIR")
    parser.add_argument("--experiment-id", default=(os.getenv("STOCK1_EXPERIMENT_ID", "default") if os.getenv("STOCK1_TASK_STORE_DIR") else None), help="将本次优化及其试验归入指定实验")
    parser.add_argument("--batch-id", help="优化批次标识；续算时必须复用原批次 ID")
    parser.add_argument("--resume", action="store_true", help="从指定批次的持久化检查点续算（grid_search/holdout/walk_forward）")
    parser.add_argument("--tags", help="逗号分隔的实验标签")
    parser.add_argument("--notes", default="", help="实验备注")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if bool(args.task_store) != bool(args.experiment_id):
        parser.error("--task-store 与 --experiment-id 必须同时提供")
    if args.resume and (not args.task_store or not args.batch_id):
        parser.error("--resume 需要同时提供 --task-store、--experiment-id 和原 --batch-id")
    if not args.task_store and (args.batch_id or args.tags or args.resume):
        parser.error("--batch-id/--tags 需要同时启用 --task-store 和 --experiment-id")

    try:
        search_path = Path(args.search_space).expanduser()
        if not search_path.is_file():
            raise FileNotFoundError(f"找不到参数搜索空间文件：{search_path}")
        space = json.loads(search_path.read_text(encoding="utf-8-sig"))
        overrides = {}
        if args.start_date:
            overrides["start_date"] = args.start_date
        if args.end_date:
            overrides["end_date"] = args.end_date
        if args.strategy:
            overrides["strategy_name"] = args.strategy
        config = load_backtest_config(args.config, overrides=overrides)

        method = "walk_forward" if args.walk_forward else (
            "holdout" if args.train_end else "grid_search"
        )
        options = {
            "objective": args.objective,
            "max_combinations": args.max_combinations,
            "min_closed_trades": args.min_closed_trades,
        }
        if method in {"grid_search", "holdout", "walk_forward"}:
            options["checkpoint_every"] = args.checkpoint_every
        if method == "walk_forward":
            options.update({
                "train_window_days": args.train_window_days,
                "test_window_days": args.test_window_days,
                "step_days": args.step_days,
            })
        elif method == "holdout":
            options["train_end"] = datetime.strptime(args.train_end, "%Y-%m-%d").date()

        batch = None
        if args.task_store:
            tags = [x.strip() for x in (args.tags or "").split(",") if x.strip()]
            registered = run_registered_optimization(
                config, space, task_store_dir=args.task_store,
                experiment_id=args.experiment_id, method=method,
                tags=tags, notes=args.notes, batch_id=args.batch_id,
                resume_execution=args.resume,
                **options,
            )
            result = registered["result"]
            batch = registered["batch"]
        elif method == "walk_forward":
            result = walk_forward_validation(config, space, **options)
        elif method == "holdout":
            result = optimize_with_holdout(config, space, **options)
        else:
            result = optimize_parameters(config, space, **options)

        if args.output:
            result["report_directory"] = str(
                export_optimization_report(result, args.output).resolve()
            )
        compact = {key: value for key, value in result.items()
                   if key not in {"results", "folds", "optimization"}}
        if result.get("method") == "grid_search":
            compact["best_params"] = result.get("best_params")
            compact["best_metrics"] = result.get("best_metrics")
        if result.get("method") == "holdout":
            compact["selected_params"] = result.get("selected_params")
            compact["train_metrics"] = result.get("train_metrics")
            compact["test_metrics"] = result.get("test_metrics")
        if batch is not None:
            compact["batch_id"] = batch["batch_id"]
            compact["experiment_id"] = batch["experiment_id"]
            compact["registration_status"] = batch["registration_status"]
        print(json.dumps(compact, ensure_ascii=False, indent=2, allow_nan=False, default=str))
        return 0
    except Exception as exc:
        print(f"参数优化失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
