# Stock1 A股量化研究系统 V1.1.0 操作使用手册

> **历史版本手册（V1.1.0，非当前发布操作依据）**：当前系统版本和功能以 README 与 V1.2.1 用户指南为准。本文中的旧版部署、数据库、API Key 和运维步骤可能不适用；不要据此执行生产数据库、备份/恢复或服务变更。生产操作以 `deploy/README.md`、`deploy/PRODUCTION_ACCEPTANCE.md` 和 `docs/DEVELOPMENT_RULES.md` 为准。


> 文档状态：随 V1.1.0 开发中的操作手册草案。本文依据仓库当前代码、Compose 配置和 API 路由编写。代码存在不代表相应功能已通过最终回归或生产验收；请以实际发布候选 SHA 对应的 API schema、CLI --help 和验收证据为准。
>
> 安全边界：本系统用于行情研究、历史回测和模拟交易，不连接券商、不访问真实证券账户、不提交实盘订单。生产环境中的数据库写入、历史行情回补、迁移、备份恢复和 Scheduler 启停均须有明确授权。

## 1. 系统用途与组成

Stock1 是 A 股量化研究系统，提供：
- 行情及证券主数据、交易日历、行情覆盖和数据质量查询；
- 技术/基本面因子计算、策略目录和策略信号研究；
- 历史回测、组合/多策略回测、参数优化、Walk-forward 验证及报告产物；
- 独立持久化的模拟账户、模拟订单、模拟成交、资金流水和持仓；
- 采集任务、恢复任务、健康状态和运维监控。

主要代码目录：`ashare/data/`（数据）、`ashare/analysis/`（因子）、`ashare/strategies/`（策略）、`ashare/backtest/`（回测/优化）、`ashare/paper_trading/`（模拟交易）、`ashare/web.py`（API）、`ashare/scheduler.py`（调度）。

## 2. 部署拓扑和前置条件

唯一支持的应用运行环境是 Docker Compose。宿主机不直接安装项目 Python 依赖，也不直接运行 Python CLI 或 pytest。

生产/类生产拓扑：
1. Linux 主机运行 Docker Engine 和 Compose 插件。
2. Stock1 API 容器监听容器内 8000 端口，持久数据写入 Docker volume 的 `/app/data`。
3. Nginx Proxy Manager（NPM）是唯一公网入口，管理域名、HTTPS 证书、续期和反向代理。
4. API 通过 NPM 管理的外部 Docker 网络被访问；不要把 API 端口直接暴露到公网。
5. Scheduler 是独立的可选 Compose profile，默认不启动。

准备工作：
- Docker Engine / Compose 插件可用；
- 已有 NPM 外部网络，默认名称 `nginx-pm_npm-network`；实际名称不同时设置 `STOCK1_PROXY_NETWORK`；
- 为数据库和备份准备持久化磁盘空间；
- 使用强随机 API Key（至少 32 字节），保护 `.env` 文件；
- 生产部署必须先审批维护窗口，不能在正在运行的行情采集任务期间随意重启或迁移。

## 3. 首次部署（仅限获批的新环境/维护窗口）

### 3.1 配置环境变量

```bash
cp .env.example .env
```

编辑 `.env`，至少设置：
- `STOCK1_API_KEY`：唯一随机密钥，至少 32 字节；
- `STOCK1_IMAGE`：发布时应使用带候选 Git SHA 的不可变镜像标签，不要用浮动的 local/latest 作为发布身份；
- `STOCK1_VCS_REF`、`STOCK1_VERSION`、`STOCK1_CREATED`：镜像构建元数据；
- `STOCK1_PROXY_NETWORK`：NPM 外部网络实际名称（如需覆盖默认值）。

默认保持：
- `STOCK1_SCHEDULER_ENABLED=false`
- `STOCK1_PRICE_LIMIT_REFRESH_ENABLED=false`
- `STOCK1_DATABASE_AUTO_INIT=false`

不要把 API Key、Tushare Token 或 webhook URL 提交到 Git。

### 3.2 校验 Compose 和构建镜像

在已审批的部署环境中执行：

```bash
export STOCK1_VCS_REF="$(git rev-parse HEAD)"
export STOCK1_VERSION=1.1.0
export STOCK1_CREATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
docker compose -f compose.yaml -f compose.npm.yaml config --quiet
docker compose -f compose.yaml -f compose.npm.yaml build
```

核对镜像标签中的 revision/version/created，确保 revision 对应已审查的候选提交。不要把未验证的镜像标记为已发布。

### 3.3 数据库初始化和迁移

初始化/迁移是显式维护操作，不是普通启动副作用。仅在隔离新库或批准维护窗口执行。先确认数据库路径、备份和迁移计划：

```bash
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python -m ashare.database_init
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db status
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db apply
```

不要对现有生产库盲目执行初始化或迁移。数据库备份/恢复最终验收必须按发布 Runbook 执行，且不能在数据库仍有活动写入时恢复。

### 3.4 启动与只读检查

经批准部署后：

```bash
docker compose -f compose.yaml -f compose.npm.yaml up -d
docker compose -f compose.yaml -f compose.npm.yaml ps
docker compose -f compose.yaml -f compose.npm.yaml logs --tail 100 stock1
curl --fail --silent https://stock.wcloude.asia/health/ready
```

以上启动命令会改变运行状态，只能用于已审批部署；日常排障优先只读检查，不要随意 restart/recreate。

## 4. NPM、HTTPS 和 API 鉴权

在 NPM 中创建/核对 Proxy Host：
- 域名：`stock.wcloude.asia`（如实际部署域名不同，以部署配置为准）；
- Scheme：`http`；
- Forward hostname：`stock1`；
- Forward port：`8000`；
- 选择 NPM 已管理的证书并启用 Force SSL；
- 确认 `X-API-Key` 请求头原样转发。

业务 API 需要在请求头中提供：

```http
X-API-Key: <你的 STOCK1_API_KEY>
```

缺少或错误的 Key 应返回 401。不要把 Key 放进 URL、截图、命令历史或公开日志。API 不应绕过 NPM 直接暴露公网。

## 5. Web 控制台和健康接口

- `/`：Web 控制台入口；
- `/health/live`：进程存活探针；
- `/health/ready`：应用就绪探针；
- `/api/v1/system/status`：系统状态；
- `/metrics`：Prometheus 指标端点（按部署网络策略限制访问）。

Web 控制台与业务 API 的鉴权要求应按部署版本实际配置验证。不要把健康探针成功等同于数据完整性或业务验收通过。

## 6. API 功能目录

API 文档以当前部署版本的 OpenAPI schema 为准。应用提供 `/api/docs` 和 `/api/redoc` 文档入口；若部署策略关闭或限制文档访问，使用受控网络查看。除健康探针等明确例外外，业务 API 使用 `X-API-Key`。

### 6.1 行情与数据质量

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/v1/stocks` | 查询证券主数据 |
| GET | `/api/v1/data-sources` | 查询数据源 |
| GET | `/api/v1/market/latest-date` | 查询最新行情日期 |
| GET | `/api/v1/market/daily-bars` | 查询日线行情 |
| GET | `/api/v1/market/coverage` | 行情覆盖概览 |
| GET | `/api/v1/market-data/coverage` | 市场数据覆盖状态 |
| GET | `/api/v1/market/valuation-coverage` | 估值数据覆盖 |
| GET | `/api/v1/data-quality` | 数据质量记录 |
| GET | `/api/v1/data-quality/summary` | 数据质量汇总 |
| GET | `/api/v1/collect/tasks` | 采集任务列表 |
| GET | `/api/v1/collect/tasks/{task_id}` | 采集任务详情 |

先检查最新交易日、行情覆盖和数据质量，再运行策略或回测。质量检查失败/缺失的数据不应被当成可信输入；发现数据异常先排查来源、日期范围和任务状态，不要通过忽略质量告警强行研究。

### 6.2 因子和策略研究

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/v1/strategies` | 策略目录 |
| GET | `/api/v1/factors` | 因子目录 |
| POST | `/api/v1/analysis/factors/calculate` | 计算因子 |
| POST | `/api/v1/strategies/run` | 运行策略研究 |

推荐流程：
1. 查询证券和行情可用范围；
2. 查询数据质量与覆盖；
3. 查询策略/因子目录，确认名称和参数；
4. 按当前 OpenAPI schema 提交计算/运行请求；
5. 检查返回的信号日期、覆盖率、质量状态和结果；
6. 保存研究参数、时间范围和结果，保证可复现。

因子和策略研究应遵循点时原则，不得使用信号日期之后的数据。研究信号不是交易指令，也不会提交真实订单。

### 6.3 历史回测

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/v1/backtests/runs` | 创建普通回测 |
| POST | `/api/v1/backtests/multi-strategy-runs` | 创建多策略回测 |
| GET | `/api/v1/backtests/runs` | 查询回测任务 |
| GET | `/api/v1/backtests/runs/{run_id}` | 查询任务详情 |
| POST | `/api/v1/backtests/runs/{run_id}/resume` | 恢复可续跑任务 |
| GET | `/api/v1/backtests/runs/{run_id}/artifacts/{artifact_name}` | 下载允许的回测产物 |

回测前需要明确：
- 起止日期、策略名称和参数；
- 股票池/证券代码；
- 初始资金、费用、滑点、成交参与率；
- 信号复权方式与执行价格复权方式；
- 仓位上限、单票上限、风险参数；
- 基准指数及适用的历史规则/公司行为数据。

回测结果受行情完整性、历史规则覆盖、策略定义、费用模型和执行假设影响。回测不是未来收益保证。回测产物仅在任务完成且文件属于该任务受管目录、文件名在允许清单内时可见/下载。不要自行拼接文件路径或访问容器内部路径。

### 6.4 参数优化和验证

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/v1/backtests/optimization-batches` | 创建优化批次 |
| GET | `/api/v1/backtests/optimization-batches` | 查询批次 |
| GET | `/api/v1/backtests/optimization-batches/{batch_id}` | 批次详情 |
| POST | `/api/v1/backtests/optimization-batches/{batch_id}/resume-registration` | 恢复结果登记 |
| GET | `/api/v1/backtests/experiments` | 查询实验记录 |

支持的优化方法包括 grid_search、holdout 和 walk_forward。API 参数约束、候选空间大小、日期窗口、试验数量和恢复条件以 OpenAPI schema 为准。中断续跑必须使用原 batch ID 和相同输入身份；不能把更改后的参数空间当成原任务续跑。优化结果需要检查样本外表现、失败折次、交易数、回撤和数据指纹，避免只看单一目标分数。

### 6.5 模拟交易（非实盘）

模拟交易 API 路径：

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/v1/paper/accounts` | 创建模拟账户 |
| GET | `/api/v1/paper/accounts` | 账户列表 |
| GET | `/api/v1/paper/accounts/{account_id}` | 账户详情 |
| POST | `/api/v1/paper/accounts/{account_id}/cash/deposit` | 模拟入金 |
| POST | `/api/v1/paper/accounts/{account_id}/cash/withdrawal` | 模拟出金 |
| POST | `/api/v1/paper/accounts/{account_id}/status` | 账户状态变更 |
| GET | `/api/v1/paper/accounts/{account_id}/positions` | 模拟持仓 |
| GET | `/api/v1/paper/accounts/{account_id}/ledger` | 资金流水 |
| GET | `/api/v1/paper/accounts/{account_id}/reconciliation` | 账务对账 |
| POST | `/api/v1/paper/accounts/{account_id}/orders` | 提交模拟订单 |
| GET | `/api/v1/paper/accounts/{account_id}/orders` | 账户订单 |
| GET | `/api/v1/paper/orders/{order_id}` | 订单详情 |
| GET | `/api/v1/paper/accounts/{account_id}/fills` | 账户成交 |
| GET | `/api/v1/paper/accounts/{account_id}/fills?order_id={order_id}` | 按订单筛选账户成交 |
| POST | `/api/v1/paper/orders/{order_id}/cancel` | 撤销剩余模拟订单 |
| POST | `/api/v1/paper/orders/{order_id}/reject` | 拒绝模拟订单 |
| POST | `/api/v1/paper/executions/daily` | 执行指定模拟交易日任务 |

建议操作顺序：创建账户 → 确认账户状态和资金 → 模拟入金 → 提交带幂等键的模拟订单 → 执行模拟撮合 → 查询订单/成交/持仓/流水 → 执行对账。实际请求字段和枚举值必须从该版本 OpenAPI schema 获取。

重要规则：
- 这是模拟账户，不是真实证券账户；
- 订单受 A 股交易日历、T+1、整手、涨跌停、停牌和资金/持仓预留规则约束；
- 重复请求应使用相同幂等键，避免重复创建；
- 取消/过期只释放未成交部分预留，已成交记录保留；
- 账户冻结期间不能假设预留资金会自动释放；
- 发现对账不一致时停止继续操作并排查，不要手工修改流水或成交记录。

## 7. 行情采集和历史数据准备

项目包含 Baostock 行情和证券主数据采集能力。CLI 的准确参数请先在容器内运行 `--help`：

```bash
docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python -m ashare.data.market_refresh_cli --help
```

查询任务详情（将 TASK_ID 替换为实际任务标识）：

```bash
docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python -m ashare.data.market_refresh_cli detail TASK_ID
```

历史回补/全量刷新可能持续较长时间，并会写数据库及访问外部数据源。执行前应明确 scope、mode、起止日期、日历覆盖起点、目标数据库和磁盘容量。不要同时对同一数据库启动多个未协调的历史回补进程。生产任务不得因部署或排障而被随意终止。

## 8. Scheduler、自动刷新和告警

Scheduler 使用独立 Compose profile，默认关闭。不得因为 API 容器健康就自动启用 Scheduler。

配置项示例：
- `STOCK1_SCHEDULER_ENABLED`：默认 false；
- `STOCK1_SCHEDULER_HOUR/MINUTE`：计划运行时间；
- `STOCK1_CALENDAR_START_DATE`：交易日历覆盖起点；
- `STOCK1_RECOVERY_INTERVAL_SECONDS`、`STOCK1_RECOVERY_BATCH_SIZE`：恢复扫描参数；
- `STOCK1_PROVIDER_MAX_ATTEMPTS`、`STOCK1_PROVIDER_RETRY_BASE_SECONDS`：数据源重试；
- `STOCK1_ALERT_WEBHOOK_URL`、`STOCK1_ALERT_TIMEOUT_SECONDS`、`STOCK1_ALERT_DEDUPE_SECONDS`：告警；
- `STOCK1_PRICE_LIMIT_REFRESH_ENABLED`：历史涨跌停采集开关，默认 false；
- `TUSHARE_TOKEN`：仅在明确启用对应采集任务且有合法权限时配置。

启用 Scheduler 是生产变更，必须先通过发布验收并获得单独授权。告警 webhook URL 和 Token 都是秘密，不应写入日志或文档。

## 9. 备份、恢复和维护

V1.1.0 保留并整合备份、SHA-256 manifest、恢复实现、维护任务、配置和相关测试；**完整备份/校验/隔离恢复验收及生产回滚演练不属于 V1.1.0 发布门禁**，按项目统一最终发布阶段执行。代码和测试必须保留，但不能把源码存在或单元测试覆盖等同于生产恢复能力已验收。

如果运维人员因独立维护需要执行恢复，应另行审批维护窗口，并严格遵循 `deploy/V1_1_0_RELEASE_RUNBOOK.md` 的安全前置条件。不得在本次 V1.1.0 验收中擅自对生产数据库执行备份、恢复、迁移或其他写操作。

## 10. 常见问题排查

| 现象 | 优先检查 |
|---|---|
| API 启动失败 | API Key 是否配置且至少 32 字节；数据库迁移状态；容器日志 |
| 401 | `X-API-Key` 是否正确；NPM 是否原样转发请求头 |
| 502/无法访问 | NPM 与 stock1 是否在同一外部网络；上游是否为 stock1:8000；容器健康状态 |
| readiness 失败 | 应用启动日志、数据库 schema/迁移版本、依赖服务 |
| 行情缺失 | 最新交易日、数据覆盖、采集任务状态、交易日历和数据源状态 |
| 策略无信号 | 股票池、参数、行情覆盖、质量过滤、信号日期 |
| 回测失败 | 请求日期/代码/参数、历史数据覆盖、历史规则文件、任务详情 |
| 优化中断 | 原 batch ID、输入指纹、检查点是否存在/损坏、参数空间是否变化 |
| 模拟订单未成交 | 交易日、停牌/涨跌停、T+1、可用资金/可卖数量、撮合日期 |
| 对账不一致 | 账户流水、成交记录、订单累计数量/费用；停止后续操作并保留证据 |

排障优先收集脱敏日志、任务 ID、run ID、batch ID、候选 SHA 和时间范围。不要分享 API Key、Token、数据库备份或含个人敏感信息的完整日志。

## 11. 安全与使用边界

- 不连接券商、不导入真实账户凭据、不进行真实下单；
- 不使用未来数据，不把回测/优化结果当作收益承诺；
- 不跳过数据质量检查；
- 不手工改写成交、账务流水或检查点文件；
- 不在生产环境随意执行数据库迁移、历史回补、Scheduler 启停或恢复；
- 不公开 API Key、Tushare Token、webhook URL；
- 不在未经批准时停止、重启、重建或替换生产容器、网络、卷和运行中的行情任务。

## 12. 发布前检查清单

- [ ] 使用准确候选 SHA 构建并记录镜像 revision/version/digest；
- [ ] Docker Compose 配置校验通过；
- [ ] Docker 内编译、依赖检查和完整回归通过；
- [ ] API Key 正确/缺失/错误场景通过；
- [ ] 健康探针、NPM HTTPS 和请求头转发通过；
- [ ] 行情覆盖、数据质量、点时因子/策略检查通过；
- [ ] 回测、优化恢复、多策略和报告产物检查通过；
- [ ] 模拟交易订单、部分成交、撤单、过期、T+1、幂等和对账检查通过；
- [ ] Scheduler 默认关闭，激活另有审批；
- [ ] 备份/恢复代码、配置和测试保持集成；完整隔离恢复验收与生产回滚演练明确列入项目统一最终发布阶段，不作为 V1.1.0 放行门禁；
- [ ] 未解决风险、证据链接和操作者签字记录完整。

只有所有强制门禁对同一个冻结候选 SHA 有证据，才可作出 GO 决策。源码审查或文档完成不能替代运行验收。
