# A股回测 V6 服务层补丁

> **归档说明：** 历史补丁交付记录（V6），仅供追溯，不是当前 development 分支的安装、升级或生产部署指南。请勿按本文 ZIP 解压和 apply_backtest_v6.py 步骤对当前代码打补丁；当前版本的正式功能范围与操作步骤以 README.md、docs/AGILE_RELEASE_PLAN.md 和 deploy/README.md 为准。本文中的数据库状态与示例日期均为历史记录，不代表当前生产环境状态。

## 内容
- `ashare/backtest/config_loader.py`：读取 YAML 的 backtest 配置段。
- `ashare/backtest/service.py`：统一服务入口、策略注册校验、报告导出。
- `ashare/backtest/cli.py`：命令行入口。
- `run_backtest.py`：项目根目录启动文件。
- `apply_backtest_v6.py`：对现有引擎实施带匹配检查的补丁。

## 安装
将 ZIP 解压到项目根目录，保持目录结构，然后执行：

```powershell
python .\apply_backtest_v6.py
```

脚本会备份被修改的 `engine.py` 和 `__init__.py` 为 `.v6.bak`。
如果源码锚点与预期不一致，脚本会停止，不会写入部分补丁。

安装脚本不会导入数据库模块，不会运行回测，不会调用行情接口，也不会修改数据库。

## 配置示例
准备正式回测前，才在 `config/config.yaml` 中增加 `backtest:` 配置段：

```yaml
backtest:
  start_date: "2025-01-01"
  end_date: "2026-12-15"
  strategy_name: "short_momentum_breakout"
  strategy_params:
    lookback: 20
    volume_period: 5
  codes: ["sh600000", "sz000001"]
  initial_cash: 1000000
  source: "baostock"
  signal_adjust_type: "qfq"
  execution_adjust_type: "none"
  benchmark_code: null
  max_position: 0.95
  max_single_weight: 0.10
  min_listing_days: 60
  lot_size: 100
  cancel_unfilled_orders_daily: true
  stop_loss_pct: 0.08
```

只查看帮助（不会读取数据库）：

```powershell
python .\run_backtest.py --help
```

当前正式数据库此前确认主要为 qfq 行情。真实回测前必须先确认未复权成交行情、交易日历、股票元数据和基准数据的完整性。
