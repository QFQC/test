"""CLI for grid search, holdout testing and walk-forward validation."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ashare.backtest.config_loader import load_backtest_config
from ashare.backtest.optimization import (
    optimize_parameters, optimize_with_holdout, walk_forward_validation,
)
from ashare.backtest.optimization_report import export_optimization_report


def build_parser():
    parser = argparse.ArgumentParser(
        prog="ashare-backtest-optimize",
        description="A 股策略参数网格优化、样本外验证与 Walk-forward 评估",
    )
    parser.add_argument("--config", default="config/config.yaml")
    parser.add_argument("--search-space", required=True, help="JSON 文件，格式为参数名到候选值数组的 mapping")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--strategy")
    parser.add_argument("--objective", default="sharpe_ratio")
    parser.add_argument("--max-combinations", type=int, default=100)
    parser.add_argument("--min-closed-trades", type=int, default=0)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--train-end", help="样本内结束日期；其后至 end-date 为样本外")
    mode.add_argument("--walk-forward", action="store_true")
    parser.add_argument("--train-window-days", type=int, default=504)
    parser.add_argument("--test-window-days", type=int, default=63)
    parser.add_argument("--step-days", type=int)
    parser.add_argument("--output", help="优化报告输出目录")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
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
        common = {
            "objective": args.objective,
            "max_combinations": args.max_combinations,
            "min_closed_trades": args.min_closed_trades,
        }
        if args.walk_forward:
            result = walk_forward_validation(
                config, space,
                train_window_days=args.train_window_days,
                test_window_days=args.test_window_days,
                step_days=args.step_days,
                **common,
            )
        elif args.train_end:
            from datetime import datetime
            train_end = datetime.strptime(args.train_end, "%Y-%m-%d").date()
            result = optimize_with_holdout(config, space, train_end=train_end, **common)
        else:
            result = optimize_parameters(config, space, **common)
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
        print(json.dumps(compact, ensure_ascii=False, indent=2, allow_nan=False, default=str))
        return 0
    except Exception as exc:
        print(f"参数优化失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
