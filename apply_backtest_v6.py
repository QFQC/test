from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "ashare" / "backtest" / "engine.py"
INIT = ROOT / "ashare" / "backtest" / "__init__.py"

def replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: 预期匹配 1 次，实际 {count} 次；未修改文件")
    return text.replace(old, new, 1)

def main():
    if not ENGINE.is_file() or not INIT.is_file():
        raise FileNotFoundError("请在项目根目录运行本脚本")
    engine = ENGINE.read_text(encoding="utf-8")
    init = INIT.read_text(encoding="utf-8")

    old_benchmark = (
        '        benchmark_data = load_backtest_data(\n'
        '            config.start_date, config.end_date, [config.benchmark_code],\n'
        '            config.source, config.signal_adjust_type,\n'
        '        )\n'
        '        if benchmark_data.empty:\n'
        '            benchmark_data = None\n'
    )
    new_benchmark = (
        '        try:\n'
        '            benchmark_data = load_backtest_data(\n'
        '                config.start_date, config.end_date, [config.benchmark_code],\n'
        '                config.source, config.signal_adjust_type,\n'
        '            )\n'
        '            if benchmark_data.empty:\n'
        '                benchmark_data = None\n'
        '        except (ValueError, FileNotFoundError):\n'
        '            benchmark_data = None\n'
    )
    engine = replace_once(engine, old_benchmark, new_benchmark, "基准数据容错")

    old_orders = (
        '        for order in todays:\n'
        '            broker.execute_order(order, day_exec.get(order.code), day)\n'
    )
    new_orders = (
        '        for order in todays:\n'
        '            broker.execute_order(order, day_exec.get(order.code), day)\n'
        '            if (\n'
        '                order.status == "rejected"\n'
        '                and not config.cancel_unfilled_orders_daily\n'
        '                and i + 1 < len(calendar)\n'
        '            ):\n'
        '                order.status = "pending"\n'
        '                order.reject_reason = None\n'
        '                order.execute_date = calendar[i + 1]\n'
        '                pending.append(order)\n'
    )
    engine = replace_once(engine, old_orders, new_orders, "未成交订单重试")

    old_qty = (
        '        quantities = target_quantities(\n'
        '            result.signals, valuation["equity"], prices, portfolio.cash,\n'
    )
    new_qty = (
        '        eligible_signals = []\n'
        '        for sig in result.signals:\n'
        '            if sig.action != "buy":\n'
        '                eligible_signals.append(sig)\n'
        '                continue\n'
        '            meta = metadata.get(sig.code, {})\n'
        '            listing_date = meta.get("listing_date")\n'
        '            if not listing_date:\n'
        '                continue\n'
        '            try:\n'
        '                listing_day = pd.to_datetime(listing_date).date()\n'
        '                sessions = signal_data[\n'
        '                    (signal_data["code"] == sig.code)\n'
        '                    & (signal_data["trade_date"].dt.date >= listing_day)\n'
        '                    & (signal_data["trade_date"].dt.date <= day)\n'
        '                ]["trade_date"].dt.date.nunique()\n'
        '            except (TypeError, ValueError):\n'
        '                continue\n'
        '            if sessions >= config.min_listing_days:\n'
        '                eligible_signals.append(sig)\n'
        '\n'
        '        quantities = target_quantities(\n'
        '            eligible_signals, valuation["equity"], prices, portfolio.cash,\n'
    )
    engine = replace_once(engine, old_qty, new_qty, "上市交易日限制")

    old_signals = '        for sig in result.signals:\n            if sig.code in queued_sell_codes:\n'
    new_signals = '        for sig in eligible_signals:\n            if sig.code in queued_sell_codes:\n'
    engine = replace_once(engine, old_signals, new_signals, "执行过滤后的信号")

    if "from .service import run_backtest_service" not in init:
        init = init.rstrip() + '\nfrom .service import run_backtest_service\n'
        init = init.replace(
            '__all__ = ["BacktestConfig", "BacktestResult", "BacktestError", "run_backtest"]',
            '__all__ = ["BacktestConfig", "BacktestResult", "BacktestError", "run_backtest", "run_backtest_service"]'
        )

    for path, content in ((ENGINE, engine), (INIT, init)):
        backup = path.with_suffix(path.suffix + ".v6.bak")
        if not backup.exists():
            shutil.copy2(path, backup)
        path.write_text(content, encoding="utf-8", newline="\n")

    print("V6 引擎补丁安装完成。原文件已备份为 .v6.bak。")
    print("未导入数据库、未运行回测、未调用行情接口、未修改数据库。")

if __name__ == "__main__":
    main()
