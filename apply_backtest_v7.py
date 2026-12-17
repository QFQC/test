from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "ashare" / "backtest" / "models.py"
ENGINE = ROOT / "ashare" / "backtest" / "engine.py"


def replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: 预期匹配 1 次，实际 {count} 次；未修改文件")
    return text.replace(old, new, 1)


def main():
    if not MODELS.is_file() or not ENGINE.is_file():
        raise FileNotFoundError("请在项目根目录运行本脚本")
    models = MODELS.read_text(encoding="utf-8")
    engine = ENGINE.read_text(encoding="utf-8")

    if "factor_data_path: Optional[str] = None" in models:
        raise RuntimeError("检测到 V7 因子数据配置已存在；为避免重复修改，安装已终止")

    models = replace_once(
        models,
        "    stock_pool: Optional[list[str]] = None\n",
        "    stock_pool: Optional[list[str]] = None\n"
        "    factor_data_path: Optional[str] = None\n",
        "回测因子文件配置",
    )
    models = replace_once(
        models,
        "        if self.max_holding_days is not None and (\n",
        "        if (\n"
        "            not isinstance(self.min_listing_days, int)\n"
        "            or isinstance(self.min_listing_days, bool)\n"
        "            or self.min_listing_days < 0\n"
        "        ):\n"
        "            raise ValueError('min_listing_days 必须是非负整数')\n"
        "        if self.factor_data_path is not None and (\n"
        "            not isinstance(self.factor_data_path, str)\n"
        "            or not self.factor_data_path.strip()\n"
        "        ):\n"
        "            raise ValueError('factor_data_path 必须是非空文件路径字符串')\n"
        "        if self.max_holding_days is not None and (\n",
        "回测参数校验",
    )

    helper = """def _load_factor_data(path, codes, start_date, end_date, strategy_name):
    \"Load precomputed, date-stamped factor snapshots from CSV; never writes to DB.\"
    if not path:
        if strategy_name in ("mid_multi_factor", "mid_fundamental_trend"):
            raise BacktestError(
                f"策略 {strategy_name} 需要历史因子文件，请配置 backtest.factor_data_path"
            )
        return None

    from pathlib import Path

    factor_path = Path(path).expanduser()
    if not factor_path.is_file():
        raise BacktestError(f"找不到历史因子文件：{factor_path}")

    try:
        frame = pd.read_csv(factor_path, dtype={"code": "string"})
    except Exception as exc:
        raise BacktestError(f"读取历史因子 CSV 失败：{exc}") from exc

    required = {"code", "trade_date"}
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"历史因子文件缺少字段：{sorted(missing)}")

    frame["code"] = frame["code"].astype("string").str.strip()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    if frame["code"].isna().any() or frame["code"].eq("").any():
        raise BacktestError("历史因子文件包含空股票代码")
    if frame["trade_date"].isna().any():
        raise BacktestError("历史因子文件包含无效 trade_date")

    fundamental_fields = {
        "roe", "profit_growth", "revenue_growth", "pe_ttm", "pb", "debt_ratio"
    }
    has_fundamentals = bool(fundamental_fields.intersection(frame.columns))
    if has_fundamentals and "report_publish_date" not in frame.columns:
        raise BacktestError(
            "历史因子包含基本面字段，但缺少 report_publish_date，拒绝使用以防未来数据泄漏"
        )
    if "report_publish_date" in frame.columns:
        frame["report_publish_date"] = pd.to_datetime(
            frame["report_publish_date"], errors="coerce"
        )
        if frame["report_publish_date"].isna().any():
            raise BacktestError("历史因子文件包含无效 report_publish_date")
        if (frame["report_publish_date"] > frame["trade_date"]).any():
            raise BacktestError(
                "历史因子存在公告日晚于因子交易日的记录，拒绝回测以防未来数据泄漏"
            )

    frame = frame[frame["code"].isin(codes)].copy()
    frame = frame[
        (frame["trade_date"].dt.date >= start_date)
        & (frame["trade_date"].dt.date <= end_date)
    ].copy()
    if frame.empty:
        raise BacktestError("历史因子文件在当前回测股票和日期范围内没有数据")
    if frame.duplicated(["code", "trade_date"]).any():
        duplicates = frame.loc[
            frame.duplicated(["code", "trade_date"], keep=False),
            ["code", "trade_date"],
        ].head(5)
        raise BacktestError(
            "历史因子存在重复 code + trade_date："
            + duplicates.to_dict("records").__repr__()
        )

    if strategy_name == "mid_multi_factor":
        needed = {"composite_score", "factor_count", "factor_coverage"}
        absent = needed - set(frame.columns)
        if absent:
            raise BacktestError(f"多因子策略缺少字段：{sorted(absent)}")
    elif strategy_name == "mid_fundamental_trend":
        needed = {
            "report_publish_date", "roe", "profit_growth",
            "revenue_growth", "pe_ttm",
        }
        absent = needed - set(frame.columns)
        if absent:
            raise BacktestError(f"基本面趋势策略缺少字段：{sorted(absent)}")

    frame = frame.sort_values(["code", "trade_date"]).reset_index(drop=True)
    return frame


"""
    engine = replace_once(
        engine,
        "def run_backtest(config):\n",
        helper + "def run_backtest(config):\n",
        "因子文件加载器",
    )
    engine = replace_once(
        engine,
        "    metadata = load_stock_metadata(codes)\n\n    benchmark_data = None\n",
        "    metadata = load_stock_metadata(codes)\n"
        "    factor_data = _load_factor_data(\n"
        "        config.factor_data_path, codes, history_start,\n"
        "        config.end_date, config.strategy_name,\n"
        "    )\n\n"
        "    benchmark_data = None\n",
        "回测因子数据读取",
    )
    engine = replace_once(
        engine,
        "        context = StrategyContext(\n"
        "            signal_date=day,\n"
        "            execute_date=next_day,\n"
        "            market_data=history,\n"
        "            stock_pool=config.stock_pool or codes,\n"
        "            metadata={\"backtest\": True},\n"
        "        )\n",
        "        factor_history = None\n"
        "        if factor_data is not None:\n"
        "            factor_history = factor_data[\n"
        "                factor_data[\"trade_date\"].dt.date <= day\n"
        "            ].copy()\n"
        "        context = StrategyContext(\n"
        "            signal_date=day,\n"
        "            execute_date=next_day,\n"
        "            market_data=history,\n"
        "            factor_data=factor_history,\n"
        "            stock_pool=config.stock_pool or codes,\n"
        "            metadata={\"backtest\": True, \"factor_data_loaded\": factor_data is not None},\n"
        "        )\n",
        "策略上下文因子数据注入",
    )
    engine = replace_once(
        engine,
        '            "benchmark_code": config.benchmark_code,\n',
        '            "benchmark_code": config.benchmark_code,\n'
        '            "factor_data_path": config.factor_data_path,\n'
        '            "factor_data_rows": 0 if factor_data is None else len(factor_data),\n'
        '            "factor_data_access": "csv read-only" if factor_data is not None else "not configured",\n',
        "回测因子元数据",
    )

    for path, content in ((MODELS, models), (ENGINE, engine)):
        backup = path.with_suffix(path.suffix + ".v7.bak")
        if not backup.exists():
            shutil.copy2(path, backup)
        path.write_text(content, encoding="utf-8", newline="\n")

    print("V7 因子数据接口补丁安装完成。原文件已备份为 .v7.bak。")
    print("仅增加 CSV 只读因子输入和时点校验；未导入数据库、未运行回测、未调用行情接口、未修改数据库。")


if __name__ == "__main__":
    main()
