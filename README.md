# Stock1 A 股量化研究系统

本仓库是 A 股量化研究与回测项目，开发主线为 `development`。系统将行情采集、数据质量、策略分析、历史回测、参数优化和任务登记分层实现。

## 项目统一工程原则

所有版本统一遵循 [项目开发、部署与验收原则](docs/DEVELOPMENT_PRINCIPLES.md)：仅 Docker/Compose 运行与验收，NPM 管理 HTTPS/域名/反向代理，保护现有生产服务，并按约定控制测试与合并门禁。该文件是跨版本的权威约定，旧文档与其冲突时以该文件为准。

## 敏捷首发策略

先交付范围收敛的 V1.0.0 单机研究服务，再按 V1.0.1、V1.1.0、V1.2.0 逐步完善运维自动化、研究数据覆盖和可靠性。首发版本不等待全部规划功能完成；但数据库、鉴权、数据完整性、备份恢复和目标主机安全验收仍是硬门槛。

具体交付范围、每个迭代的验收条件和 V2 回测延期事项见 [敏捷发布计划](docs/AGILE_RELEASE_PLAN.md) 与 [生产验收清单](deploy/PRODUCTION_ACCEPTANCE.md)。


## 主要模块

| 模块 | 路径 | 作用 |
|---|---|---|
| 数据采集 | `ashare/data/` | Baostock 行情、股票主数据、交易日历、采集任务和续采 |
| 数据库模型 | `ashare/database.py` | SQLite 表结构和 Session |
| 策略 | `ashare/strategies/` | 短线、中线、多因子及点时估值质量策略 |
| 因子与指标 | `ashare/analysis/` | 因子、技术指标和注册服务 |
| 回测 | `ashare/backtest/` | T+1 撮合、费用、风险、公司行为、检查点和报告 |
| 自动化测试 | `tests/` | 隔离数据库回归测试 |
| Web/API | `ashare/web.py` | 研究运维看板、健康检查、行情/数据源/任务/回测登记查询，以及无写入/无下单的因子计算和策略信号 API |
| 定时调度 | `ashare/scheduler.py` | 交易日增量刷新、异常任务恢复与每日 SQLite 在线备份校验 |
| CI | `.github/workflows/` | 功能完成后的手动回归与构建工作流 |

## 环境

- Python 3.13
- SQLite
- Windows PowerShell 可作为本地开发终端

安装当前基础运行/测试依赖：

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

# 开发/测试环境额外安装 pytest
python -m pip install -r requirements-dev.txt
```

建议使用虚拟环境。不要把 `.venv/`、`__pycache__/`、本地数据库、备份和临时补丁目录提交到 Git。

## Web 管理界面与研究 API

安装依赖后可启动本机研究控制台：

```powershell
$bytes = New-Object byte[] 32
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$env:STOCK1_API_KEY = [Convert]::ToBase64String($bytes)
python -m ashare.database_init
python migrate.py apply --database data/ashare.db
python database_admin.py verify --database data/ashare.db
python -m ashare.web
```

默认仅监听 `127.0.0.1:8000`。首次启动前先初始化 ORM 表并执行版本化迁移；生产容器关闭导入时自动建表，并在启动时强制检查全部当前迁移版本及 bootstrap 恢复点登记。浏览器打开 `http://127.0.0.1:8000/`，输入至少 32 字节的随机 API Key 后查看股票主数据、采集任务、策略与因子目录，并进行因子计算和策略信号研究。API 文档位于 `/api/docs`。

- `/health/live` 和 `/health/ready` 提供存活/就绪探针。
- `/api/v1/stocks`、`/api/v1/data-sources`、`/api/v1/data-quality`、`/api/v1/market/latest-date`、`/api/v1/market/daily-bars`、`/api/v1/market/coverage`、`/api/v1/analysis/factors/calculate`、`/api/v1/strategies/run`、`/api/v1/collect/tasks`、`/api/v1/collect/tasks/{task_id}`、`/api/v1/strategies`、`/api/v1/factors`、`/api/v1/backtests/runs`、`/api/v1/backtests/experiments` 和 `/api/v1/backtests/optimization-batches` 均为只读查询或无状态研究计算接口，要求 `X-API-Key`。就绪探针同时检查 SQLite 外键约束和 busy timeout；受 API Key 保护的 `/metrics` 提供 Prometheus 请求计数和耗时指标。
- `STOCK1_API_KEY` 必须配置至少 32 字节的随机密钥；未配置或密钥过短时应用启动失败，不开放匿名业务接口。
- 回测任务目录通过 `STOCK1_TASK_STORE_DIR` 指定。
- 策略信号和因子计算接口只进行研究计算，不提交订单、不连接券商，也不写入行情数据库。策略信号接口仅接受最新可用行情日期，历史策略评估必须使用回测引擎，避免当前股票主数据造成前视偏差。迁移 `0006` 后，旧日线记录的 `tradestatus` 等字段为空；迁移 `0007` 后，旧记录的估值与历史 ST 字段也为空。需通过 `python -m ashare.data.market_refresh_cli create --scope all --mode history --start-date 2020-01-01 --end-date YYYY-MM-DD` 回补日线，再使用 `valuation_snapshot_cli` 回填点时估值；风险过滤策略信号会拒绝交易状态或历史 ST 状态缺失的最新记录。新增 `mid_valuation_quality` 策略可直接使用日线估值快照与趋势指标，不依赖外部因子 CSV。远程部署必须放在 TLS 反向代理和网络访问控制之后，并妥善管理密钥。

## Docker 部署

仓库提供 `Dockerfile`、`compose.yaml` 和 `.env.example`。首次部署步骤、持久化目录、健康检查、备份恢复和安全边界见 `deploy/README.md`。默认只绑定本机回环地址，远程访问必须通过 TLS 反向代理和访问控制。

## 数据库位置与维护

默认数据库配置位于 `config/config.yaml`：

```yaml
database:
  type: sqlite
  path: data/ashare.db
```

正式行情库为本机的 `data/ashare.db`。数据库初始化模块 `ashare.database` 在导入时会调用初始化逻辑，因此：

连接工厂现已支持显式指定数据库路径，且连接工厂本身不会创建表或执行迁移：

- `create_database_engine(path, create_parent=False)`：创建独立 SQLite Engine，并统一启用外键约束与忙等待；默认不创建父目录、不创建表。
- `create_session_factory(engine)`：为指定 Engine 创建独立 Session 工厂。
- `init_database(path)`：显式初始化指定数据库的 ORM 表结构；不传路径时继续使用配置中的默认数据库。
- 现有全局 `engine`、`SessionLocal` 和 `get_session()` 接口保持兼容。

维护工具应优先使用显式路径的连接工厂，避免误连默认行情库。连接工厂不会替代版本化迁移；生产结构变更仍必须通过 `migrate.py` 执行。


- 只做静态源码检查时，不要导入 `ashare.database`。
- 回测行情读取通过 SQLite `mode=ro` 只读连接，不执行 ORM 初始化。
- 采集服务会向配置的数据库写入数据。
- 数据库升级脚本属于显式维护操作，执行前必须备份并核对目标数据库。
- 不要在开发阶段执行生产数据库迁移、真实行情采集或真实回测。

### 数据库完整性、备份与恢复

`database_admin.py` 提供 SQLite 在线备份、完整性校验和显式恢复。备份使用 SQLite Online Backup API，完成后检查 `integrity_check` 与 `foreign_key_check`：

```powershell
# 检查数据库完整性
python database_admin.py verify --database .\data\ashare.db

# 创建时间戳备份，默认写入 data\backups
python database_admin.py backup --database .\data\ashare.db

# 指定备份目录
python database_admin.py backup --database .\data\ashare.db --backup-dir .\_backup_manual
```

恢复是破坏性维护操作。必须先停止所有使用该数据库的进程，并确认目标数据库路径与备份文件；若备份旁存在 `.sha256` 清单，程序会先校验文件名和 SHA-256，再验证 SQLite 完整性；恢复时还会拒绝非空 WAL，并在目标库存在时先创建当前库恢复点：

```powershell
python database_admin.py restore --backup .\data\backups\ashare_backup_YYYYMMDD_HHMMSS_ffffff.db --database .\data\ashare.db --confirm
```

请将备份复制到与工作目录/设备隔离的安全位置，并定期实际演练恢复。仅有本机备份不能抵御磁盘或主机故障。不要在数据库仍被采集服务或其他进程使用时恢复。

### 版本化数据库迁移

`migrate.py` 将既有数据库升级脚本纳入统一版本登记，当前包括 `0007_daily_valuation_fields`（日线估值指标与点时 ST 字段）。它不会自动创建缺失数据库；必须明确指定一个已存在的 SQLite 数据库。迁移状态查询不写库，`plan` 只显示待执行项，只有显式 `apply` 才会执行：

```powershell
# 只读查看迁移状态
python migrate.py --database .\data\ashare.db status

# 查看执行计划，不修改数据库
python migrate.py --database .\data\ashare.db plan

# 执行迁移（维护窗口内操作）
python migrate.py --database .\data\ashare.db apply
```

迁移登记包含版本、描述、脚本 SHA-256、执行时间和迁移前备份路径。已登记迁移的脚本校验和发生变化或数据库存在未知迁移版本时，程序会拒绝继续。首次初始化迁移登记表前，运行器会先创建数据库恢复点，并将该恢复点路径和创建时间登记在 `schema_migration_bootstrap`；每个旧迁移脚本也会在执行前创建自己的恢复点。首次执行前仍建议额外手动执行一次 `database_admin.py backup`，并将备份复制到独立存储。

迁移仅在隔离测试数据库上通过自动化验证；首次生产部署前，必须在生产数据库副本上完成迁移演练、校验数据行数和外键完整性，并制定恢复步骤。不要直接对唯一的数据副本运行迁移。

当前 `development` 分支不跟踪 SQLite 数据库、备份或压缩补丁产物；`.gitignore` 与 CI 文件扫描会继续阻止这类运行数据进入后续提交。历史 Git 提交是否曾包含此类文件，需另行做历史敏感信息与仓库体积审计，不等同于当前分支仍跟踪这些文件。

## 市场数据刷新

V1.1.0 的父任务编排会依次处理股票主数据、交易日历、日线计划/采集、点时估值与 ST 快照、数据质量、行情完整性和任务汇总。父任务事件记录保存在 `collect_logs`，日线采集继续复用原子任务、租约和断点续采。当前 Baostock 日线采集适配范围为沪深市场；北京市场股票会在计划中标记为不支持并跳过，不会回退调用东方财富历史行情接口。Baostock 登录与查询请求支持有上限的指数退避重试；分页完整性异常仍会直接失败，不会把不完整结果当成成功。重试次数和基础等待秒数分别由 `STOCK1_PROVIDER_MAX_ATTEMPTS`（1–5）与 `STOCK1_PROVIDER_RETRY_BASE_SECONDS`（0.1–10）控制。

查看命令：

```powershell
python -m ashare.data.market_refresh_cli --help
python -m ashare.data.market_refresh_cli detail TASK_ID
```

以下命令会连接配置数据库、登录 Baostock 并写入数据，只能在确认数据库路径、网络条件和备份后由操作者主动执行：

```powershell
python -m ashare.data.market_refresh_cli create --scope all --mode incremental
python -m ashare.data.market_refresh_cli resume TASK_ID
```

范围支持 `all`、`pool`、`codes`；模式支持 `incremental`、`history`。增量模式按每只股票现有最新行情日期的次日开始，不会自动扫描并补齐更早的历史断档；发现断档时应使用 `history` 模式指定日期区间补齐。历史补齐需要显式提供起始日期。恢复时系统会校验原计划和子任务关联，不会凭空猜测或重复创建已关联的子任务。


每次增量刷新还会通过 Baostock 全市场日线快照采集对应结束交易日的 `pe_ttm`、`pb_mrq`、`ps_ttm`、`pcf_ncf_ttm` 和历史 `is_st` 标记，单独保存为 `adjust_type=none` 的点时记录；读取前复权/后复权日线时，会按股票代码和交易日关联这些估值字段。新增因子 `market_pe_ttm`、`market_pb_mrq`、`market_ps_ttm`、`market_pcf_ncf_ttm` 和 `market_is_st` 使用交易日快照，不依赖财报公告日期。当前自动刷新只采集每次任务的结束交易日；更早历史日期尚未自动回填，回测使用这些因子前必须先确认对应日期的快照覆盖。

如需为历史回测补齐估值快照，可按已同步的交易日历逐日回填。每个交易日单独提交，重复执行会按唯一键幂等更新；中断后可重新执行相同日期区间（已完成日期会被安全覆盖，不会产生重复行）。该操作会发起较多 Baostock 请求，应先估算交易日数量并设置合适的请求间隔：

```powershell
# 只读预览交易日数量与区间
python -m ashare.data.valuation_snapshot_cli plan --start-date 2020-01-01 --end-date 2026-12-16

# 逐交易日采集；默认每个日期之间等待 0.5 秒
python -m ashare.data.valuation_snapshot_cli run --start-date 2020-01-01 --end-date 2026-12-16 --delay-seconds 0.5
```

## 回测

回测入口：

```powershell
python run_backtest.py --help
```

可复制 `config/backtest.example.yaml` 并按研究需求修改。回测配置与系统数据库路径分开：行情数据库路径仍从 `config/config.yaml` 的 `database.path` 读取。

默认执行行情口径为未复权 `none`；使用复权价格近似成交必须显式启用 `allow_adjusted_execution`。回测采用 T 日收盘生成信号、下一交易日开盘尝试成交的时序；撮合使用日线 OHLCV 和参与率近似，不等同于逐笔委托簿或真实成交回放。撮合会拒绝包含 NaN/无穷大或无效涨跌停价的行情输入。若基本面数据没有公告时刻，策略截面和回测加载器只接受公告日期严格早于信号交易日的记录，同日公告一律排除，避免把收盘后披露误用于当日收盘信号。默认仍按单次回测配置使用固定佣金、最低佣金、印花税和过户费率。可配置 `historical_fee_schedule_path` 提供 `effective_from`、`effective_to`、`source`、`commission_rate`、`min_commission`、`stamp_duty_rate`、`transfer_fee_rate` 七列的历史费率 CSV（`source` 必须注明费率来源）；日期区间重叠会拒绝加载，已配置但成交日期无唯一费率覆盖时拒绝成交，不回退固定费率。每笔订单在首次成功成交时锁定当日费率，跨费率生效日的未完成订单后续部分成交沿用该订单费率。历史费率表应来自实际券商合同/交易所政策并明确来源，系统不会替用户推断历史佣金折扣。

仓位控制支持等权和波动率风险预算两种模式：`position_sizing_mode` 可设为 `equal_weight` 或 `risk_budget`；`max_position`、`max_single_weight`、`max_industry_weight` 分别限制组合、单股和行业暴露。风险预算模式根据历史收益波动率估算目标权重，波动率数据缺失或为零时回退到等权。行业上限只有在配置并成功加载历史行业分类文件时才启用；缺少历史行业数据时不会假装具备行业约束。报告包含组合暴露、集中度、行业风险和已实现交易归因。

回测会尝试读取可选的历史数据文件：

- 历史证券状态（停牌、退市、ST）
- 公司行为（现金分红、送转、配股、拆并股）
- 历史交易费率（佣金、最低佣金、印花税、过户费的生效日期区间）

送转 CSV 可提供 `share_ex_date`；未提供时按登记日后的首个交易日推定。送转股在除权日先计入经济持仓与净值，但在 `share_credit_date` 前保持不可卖；到账日才转为可交易股数。建议优先使用来源明确的实际除权日。

公司行为、退市结算和证券换股 CSV 中会由日线回测循环执行的日期（登记日、现金除息日、送转除权日、现金派息日、股份到账日、配股缴款/到账日、拆并股生效日、退市结算日、换股生效日）必须对应回测交易日历中的交易日。若日期落在非交易日，回测会在开始前明确报错，而不再静默跳过事件；请按可靠事件资料核对并填写实际执行交易日。该校验只验证日期与本地交易日历相符，不代表事件来源或覆盖范围已经得到外部核实。 公司行为 CSV 中所有非空日期字段（包括现金除息/派息、送转到账/除权、配股缴款/到账及拆并股生效日期）都会逐字段解析；任何非空但格式错误的日期都会拒绝加载，避免被当作缺失事件静默忽略。

现金分红在除息日按登记日持仓数量及预扣税率确认为股利应收资产，计入组合净值但不计入可用现金；到 `cash_pay_date` 才转为现金。 股利应收状态会写入回测检查点并参与续跑校验；由于该会计语义变更，旧语义版本的引擎检查点会因输入指纹版本不匹配而拒绝续跑，需从头重新执行该回测。公司行为 CSV 可提供 `cash_ex_date`；非严格模式未提供时按登记日后的首个本地交易日推定并发出警告，严格模式则要求明确提供 `cash_ex_date`。多策略模式按登记日各策略持仓分配应收权益，并在派息日结算。该会计处理以 CSV 的登记日、除息日、税率和派息日准确为前提；若缺少或误报事件资料，仍可能产生净值偏差。

- 退市现金结算
- 证券换股变更
- 逐日历史涨跌停价或生效日期规则
- 历史行业分类
- 历史因子快照

这些文件必须具有正确的历史时点口径。缺失或覆盖不足时，系统会警告或按保守规则拒绝成交；不能把当前证券状态、当前行业分类或当前财报数据直接当作历史事实。因子公告日校验是必要条件，但不能替代上游数据的时点去重和修订处理。 历史因子快照还会校验已知数值字段的格式、无穷大、因子数量非负整数和覆盖率 [0,1]；缺失因子值仍允许存在，以便由策略按实际覆盖率处理。

`corporate_action_strict` 默认为 `false`。显式设为 `true` 时，除必须配置并存在 `corporate_actions_path` 外，还必须提供相邻覆盖清单 `<corporate_actions_path>.manifest.json`。清单格式见 `docs/corporate-actions-manifest.example.json`，需声明 `schema_version=1`、`source`、`coverage_start`、`coverage_end`、`coverage_complete=true`、`csv_sha256`（对应 CSV 文件的 SHA-256）和 `covered_codes`（可用 `*` 声明全证券范围）。系统会校验清单覆盖整个回测区间及全部回测证券、CSV 校验和匹配，并把清单声明纳入输入指纹。该清单是数据提供方的完整性声明；系统无法仅凭清单独立证明上游事件真实、准确或无遗漏。

PowerShell 可用以下命令计算 CSV 摘要，并将输出的 64 位十六进制值填入清单的 `csv_sha256`：

```powershell
(Get-FileHash .\data\corporate_actions.csv -Algorithm SHA256).Hash.ToLowerInvariant()
```


示例：

```powershell
python run_backtest.py --config config/backtest.example.yaml --output reports
```

该命令读取行情数据库，不写行情数据库；但会在指定输出目录写回测报告、检查点或任务注册文件（取决于参数）。

## 参数优化与任务登记

参数优化入口：

```powershell
python run_backtest_optimization.py --help
```

示例搜索空间见 `config/search_space.example.json`，参数名和值必须符合所选策略的参数校验规则。支持网格搜索、样本外 holdout 和 walk-forward：

```powershell
# 网格搜索
python run_backtest_optimization.py --config config/backtest.example.yaml --search-space config/search_space.example.json --output reports\optimization

# 样本内选择参数，样本外区间只验证一次
python run_backtest_optimization.py --config config/backtest.example.yaml --search-space config/search_space.example.json --train-end 2024-12-31 --output reports\holdout

# 滚动 Walk-forward
python run_backtest_optimization.py --config config/backtest.example.yaml --search-space config/search_space.example.json --walk-forward --train-window-days 504 --test-window-days 63 --step-days 63 --output reports\walk_forward
```

优化会重复执行回测，属于计算任务；必须先确认行情库、历史状态、公司行为和费率口径。网格搜索只在指定样本内选优；Holdout 和 Walk-forward 用于样本外检查，仍不能消除过拟合或保证未来收益。

如需将每次试验登记到 JSON 实验注册表，同时提供 `--task-store` 和 `--experiment-id`：

```powershell
python run_backtest_optimization.py --config config/backtest.example.yaml --search-space config/search_space.example.json --task-store .\backtest_tasks --experiment-id ma-research-2025 --batch-id ma-grid-001 --tags research,ma --output reports\ma-grid-001
```

任务和优化批次登记不依赖行情数据库。可查看批次、单个批次详情并执行只读一致性审计：

```powershell
python -m ashare.backtest.registry_cli --store .\backtest_tasks list
python -m ashare.backtest.registry_cli --store .\backtest_tasks optimization-batches --experiment-id ma-research-2025
python -m ashare.backtest.registry_cli --store .\backtest_tasks optimization-show ma-grid-001
python -m ashare.backtest.registry_cli --store .\backtest_tasks audit --strict
```

## 自动化测试

测试使用临时 SQLite 数据库，不应连接正式行情库。运行：

```powershell
python -m compileall -q ashare
pytest -q tests
```

GitHub Actions 的 `Stock1 project-wide isolated CI` 会在推送到 `development` 时自动运行，也支持通过 `workflow_dispatch` 手动选择发布分支。集中开发期间，`dev-1.1.0` 的功能提交不会逐次触发完整回归；功能冻结后应手动选择该分支，对固定候选 SHA 统一验收。阻塞性 V1.1.0 工作流包含 Linux 测试套件（明确排除六个延期的 V2 回测/账务测试文件）、Windows 四分片测试、Docker Compose/镜像/备份恢复 smoke 和 Nginx 配置验证；六个延期文件另在 `continue-on-error` 的独立证据任务中运行，不作为 V1.1.0 阻塞门禁。若需要运行完整 `pytest -q tests`，应在隔离环境中单独执行并记录结果。CI 不运行真实行情采集、生产数据库迁移或真实数据回测。只读运行状态接口 `GET /api/v1/system/status` 可查看 Python 版本、数据库文件/WAL 大小、磁盘可用空间和调度器配置状态；`GET /api/v1/market/valuation-coverage` 可按交易日查看点时估值快照覆盖。控制台在连接 API 后展示这些诊断信息。

## 重要维护约定

1. 日线行情唯一键为 `code + trade_date + adjust_type + source`。
2. 行情写入必须在调用方事务中完成；调用方提供 Session 时，存储函数不擅自提交。
3. 采集任务通过 worker ID、递增租约版本和心跳避免旧执行器继续写入。
4. 回测数据库连接必须保持只读。
5. 数据源、复权口径、历史状态、涨跌停规则和公司行为必须在报告中可追溯。
6. 不把真实数据库、备份、日志、虚拟环境和构建产物提交到源码仓库。
7. 新功能先补隔离测试，再合并到 `development`；最终统一做全项目回归和安全边界检查。

## 当前版本边界

系统的日线撮合是基于日线数据的模拟执行，不是交易所逐笔撮合；历史规则和公司行为的准确性取决于外部 CSV 的来源、完整性与时点质量。回测结果仅用于研究，不能视为实盘收益承诺。


最终统一回归与上线验收门禁见 `docs/validation-plan.md` 和 `deploy/PRODUCTION_ACCEPTANCE.md`。项目 CI 的阻塞门禁包含 Linux/Windows Python 3.13 测试、Docker Compose 配置校验、生产镜像构建与备份/恢复 smoke、Nginx TLS 反向代理配置语法检查；延期的 V2 测试在独立非阻塞任务中运行。CI 未针对冻结候选 SHA 实际运行并留存证据前，不视为验收通过。
