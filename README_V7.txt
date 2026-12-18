# A股量化回测 V7：历史因子数据接口

> **归档说明：** 历史补丁交付记录（V7），仅供追溯，不是当前 development 分支的安装、升级或生产部署指南。请勿按本文 ZIP 解压和 apply_backtest_v7.py 步骤对当前代码打补丁；当前版本的正式功能范围与操作步骤以 README.md、docs/AGILE_RELEASE_PLAN.md 和 deploy/README.md 为准。本文描述的接口与校验范围不构成当前版本的验收结论。

## 本版内容
- BacktestConfig 新增 `factor_data_path`。
- 回测引擎可读取外部 CSV 历史因子快照，仅读取，不写数据库。
- 将因子历史传入 StrategyContext.factor_data。
- 校验 code + trade_date 唯一性。
- 如果因子包含基本面字段，必须提供 report_publish_date，且公告日不得晚于 trade_date。
- `mid_multi_factor` 和 `mid_fundamental_trend` 在没有因子文件时会明确拒绝启动。
- `min_listing_days` 增加非负整数校验。

## 安装
将 ZIP 解压到项目根目录，合并 ashare 目录（不要删除原目录），然后执行：

```powershell
python .\apply_backtest_v7.py
```

安装脚本只修改：
- ashare/backtest/models.py
- ashare/backtest/engine.py

原文件分别备份为 `.v7.bak`。若安装脚本提示锚点不匹配，请停止，不要手工修改。

## 因子 CSV 字段约定
必需：
- code
- trade_date

基本面字段（存在任意一个时，必须有 report_publish_date）：
- roe
- profit_growth
- revenue_growth
- pe_ttm
- pb
- debt_ratio

多因子策略额外要求：
- composite_score
- factor_count
- factor_coverage

基本面趋势策略额外要求：
- report_publish_date
- roe
- profit_growth
- revenue_growth
- pe_ttm

每个 code + trade_date 只能有一行。因子行必须代表该交易日收盘时已经可获得的信息；公告日校验是必要条件，但并不能替代上游对财报期、修订公告和同日多次公告的正确去重与时点选择。

## config/config.yaml 配置示例
```yaml
backtest:
  start_date: "2025-01-01"
  end_date: "2026-12-15"
  strategy_name: "mid_fundamental_trend"
  factor_data_path: "data/factors/factor_snapshots.csv"
```

路径相对当前工作目录解析。当前版本只支持 CSV，不自动计算因子、不采集财务数据、不创建数据库表。
本补丁仅完成接口与基础防泄漏校验；没有进行真实回测或运行项目测试。
