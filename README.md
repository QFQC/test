# Stock1 V1.3.0 · A 股量化研究与模拟交易系统

Stock1 提供 A 股行情数据管理、技术指标、市场筛选、历史上涨概率模型、个人自选股、模拟交易和浏览器账户系统。它是研究与模拟交易工具，不连接券商，不提交真实订单，也不保证投资收益。

## V1.3.0 功能范围

V1.3.0 完成 14 个批准模块的功能开发，覆盖全局工作区、研究工作台、专业图表、智能选股、自选股、个股研究、AI 研究助手、策略实验室、策略回测、模拟交易、模型管理、智能预警、数据中心和系统设置。

- AI 研究助手支持服务端 Provider 配置/连接检查、有限重试、证据快照核验、事实/计算/推断/建议分类；用户自有证据明确标为未验证。
- 策略与回测支持版本化参数快照、样本外/WFO 证据、回测任务恢复和可追溯交易归因；缺失证据不伪造。
- 模拟交易支持 FIFO 成交归因、现金分红持有批次税务、配股认购及实际配发确认结算；不连接券商、不提交真实订单。
- 智能预警支持多类型规则、PIT/质量门禁、触发快照、规则版本、站内通知偏好和有限失败恢复；没有可信事件源或外部通知 Provider 时明确 unavailable。
- 数据中心提供公告来源记录、分页扫描摘要、任务详情与安全恢复入口；来源覆盖证明与生产运行证据仍须上线后核验。
- 所有行情、财务、公告、模型和回测结论遵守来源、采集时间、质量与 PIT 约束；证据不足时失败关闭或明确不可用。

## V1.2.0 基础功能

- **普通用户账户**：注册、登录、退出、修改密码、管理员重置密码、会话失效与登录失败锁定。
- **股票研究**：MA、EMA、MACD、RSI、CCI、KDJ、布林带、ATR、成交量指标和 OBV。
- **市场筛选**：交易所、行业、价格、涨跌幅、换手率、PE、PB 条件筛选。
- **财务指标**：支持 Baostock 免费季频财务指标采集，Tushare Pro 作为可选来源；缺失字段保持为空，不伪造基本面结论。
- **历史模型**：按 1/3/5/10/20 个交易日预测周期训练逻辑回归基线，使用时间顺序划分训练、校准、验证和测试集。
- **概率排名**：按上涨概率、风险等级、交易所和行业筛选，显示主要模型特征贡献。
- **自选股票池模型**：按用户提交的最多 100 只股票训练独立池内模型，结合历史行情、估值及公告日可用的免费财务指标，并提供池内概率推荐；历史 walk-forward 与线上推理共用同一数据加载器、PIT 财务连接和每日滚动 240 日训练窗口。
- **V1.2.1 模型生命周期**：不可变候选工件绑定 walk-forward 样本外证据；通过后进入模拟账户 shadow 灰度，自动模拟撮合、费用和滑点入账、逐日净值核算、风险监控、冠军晋级与异常回滚。灰度账户必须专用且订单带候选版本归因；缺行情、未处理公司行动、账务不一致或行情质量不通过均失败关闭。
- **个人自选股**：创建自选列表，添加和移除股票。
- **模拟交易**：多模拟账户、资金存取、限价委托、撤单、历史撮合、T+1、涨跌停、成交量参与率、费用、持仓估值和账户收益。
- **MySQL**：使用已有 MySQL 8.0.16+，不需要新增 MySQL 容器。


## V1.2.1 模型自动晋级与模拟灰度

模型训练完成后，调用 `POST /api/v1/models/stock-pool/optimize` 运行 walk-forward 优化。系统先按各折优化结果确定中位数部署参数，再使用这组固定参数重新执行完整 walk-forward；只有固定部署参数的全部 OOS 折次、交易数量、数据质量、PIT 财务数据和含交易成本的评估均满足门槛，服务端才登记不可变候选工件并启动 shadow 灰度。优化请求不能自行提交晋级指标或数据来源证明。

随后为该候选绑定一个**从未执行过的专用模拟账户**：账户必须无历史订单、成交、持仓和额外账本事件；开户入金必须与初始现金、当前现金一致，预留资金必须为零。

- `POST /api/v1/models/stock-pool/rollout-account`：绑定账户。
- `GET /api/v1/models/stock-pool/shadow-predictions`：查看候选模型当前推荐和候选版本标记。
- `GET /api/v1/predictions/stock-pool`：继续使用现有冠军；shadow 期间不会提前切换到候选。

调度器的模型监控每 300 秒检查执行归因、费用和逐日净值。候选模拟订单由调度器自动生成并在下一交易日按已验证的未复权行情及涨跌停快照撮合。自动模拟执行需要同时启用：

```dotenv
STOCK1_PRICE_LIMIT_REFRESH_ENABLED=true
STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED=true
STOCK1_PRICE_LIMIT_PROVIDER=baostock
STOCK1_PRICE_LIMIT_BAR_SOURCE=baostock
STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR=17
STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE=45
STOCK1_MODEL_LIFECYCLE_MONITOR_SECONDS=300
```

同时通过 Compose scheduler profile 启动调度服务（例如 docker compose --profile scheduler up -d scheduler）。灰度专用账户在候选验证期间禁止人工下单，只允许对应候选执行器创建订单。自动执行仅作用于模拟账户，不连接券商。净值核算始终使用通过质量审核的未复权收盘价，不前向填充缺失价格；持仓期间复权因子必须完整且无公司行动跳变；现金流水与成交必须对账一致；持仓期间复权因子变化会被视为未处理公司行动并阻止晋级。灰度至少需要 20 个有效交易日及足够的已完成交易，满足 OOS 风险收益门槛后才可晋级。没有绑定账户的候选在 24 小时后回滚，灰度最长 60 天。

## 浏览器入口

- `/register`：创建普通用户账户
- `/login`：登录
- `/forgot-password`：查看管理员密码重置指引
- `/research`：股票研究、自选股、模型训练和概率排名
- `/paper`：模拟交易和组合估值

浏览器使用 HttpOnly 会话 Cookie。旧的 `STOCK1_API_KEY` 仍可用于兼容的管理/自动化 API 调用，但普通用户不需要 API Key。

## 数据库配置与首次初始化

生产环境使用用户已有的 MySQL 服务。应用和 scheduler 使用同一个 `STOCK1_DATABASE_URL`，例如：

```dotenv
STOCK1_DATABASE_URL=mysql+pymysql://stock1:CHANGE_ME@mysql-host:3306/stock1?charset=utf8mb4
STOCK1_DATABASE_AUTO_INIT=false
STOCK1_COOKIE_SECURE=true
STOCK1_PUBLIC_URL=https://your-stock1-domain.example
```

1. 在现有 MySQL 实例中准备一个专用的空应用数据库和数据库账号。
2. 空数据库执行 `sql/v1.2.0_init_mysql.sql`；已有 V1.1.0 数据库先执行 `sql/v1.2.0_upgrade_mysql.sql`。随后按顺序执行全部 V1.2.1 生命周期迁移：`sql/v1.2.1_model_lifecycle_mysql.sql`、`sql/v1.2.1_rollout_nav_mysql.sql`、`sql/v1.2.1_rollout_account_source_mysql.sql`、`sql/v1.2.1_candidate_scoped_rollout_accounts_mysql.sql`、`sql/v1.2.1_promotion_observation_mysql.sql`、`sql/v1.2.1_paired_incumbent_comparison_mysql.sql`、`sql/v1.2.1_paired_order_batch_mysql.sql`、`sql/v1.2.1_paired_market_input_fingerprint_mysql.sql`。已有 V1.2.0 数据库只执行尚未登记的迁移。
3. 在目标数据库备份完成后，执行 V1.3.0 增量迁移。脚本要求显式数据库名、权限为 600/400 的 MySQL 客户端凭据文件和确认值；会检查 V1.2.1 前置迁移、按 0023–0056 顺序应用缺失迁移、跳过已登记迁移、拒绝部分登记状态并核对全部 34 个版本：

```bash
MYSQL_DATABASE=stock1 \
MYSQL_DEFAULTS_EXTRA_FILE=/secure/path/stock1-mysql.cnf \
STOCK1_MIGRATION_CONFIRM=apply-v1.3.0 \
  ./scripts/apply_v130_mysql_migrations.sh
```

凭据文件应仅由数据库维护账号读取，包含 `[client]` 下的 host、user、password、port。已有 V1.2.1 数据库直接执行第 3 步；V1.2.0 数据库须先补齐全部 V1.2.1 迁移。
4. 配置 `.env` 中的 `STOCK1_DATABASE_URL`。
5. 构建并升级应用服务。

由于新 MySQL 数据库只有空表结构，升级后先刷新证券主数据和行业分类：

```bash
docker compose -f compose.yaml -f compose.npm.yaml exec -T stock1 \\
  python -m ashare.data.stock_master_cli refresh
```

证券主表建立后，再按实际历史区间执行一次历史行情初始化（该任务可能耗时较长）：

```bash
docker compose -f compose.yaml -f compose.npm.yaml exec -T stock1 \
  python -u -m ashare.data.market_refresh_cli create \
  --scope all --mode history \
  --start-date 2020-01-01 \
  --calendar-start-date 2020-01-01
```

初始化脚本只创建应用表和版本登记，不创建 MySQL 服务、容器、数据库或数据库账号。它面向空应用数据库，不应直接对包含其他业务表的共享数据库执行。已有 V1.2.0 数据库需执行一次 `sql/v1.2.0_daily_price_limit_no_limit.sql` 以允许明确标记新股无涨跌幅限制日。MySQL 模式下不要运行 SQLite 的 `database_init` 或 `migrate.py` 命令。

## 免费财务指标采集

首次全市场历史采集（免费 Baostock，无需 Token）：

```bash
python -m ashare.data.fundamental_refresh_cli --start-date 2007-01-01 --end-date YYYY-MM-DD
```

首次采集完成后，可同时设置 `STOCK1_SCHEDULER_ENABLED=true` 和 `STOCK1_FUNDAMENTAL_REFRESH_ENABLED=true`，每天 19:00 自动增量更新。增量任务对最近 180 天公告数据进行重查和幂等更新；单股采集可使用 `--scope one --code sh600000`。

## 管理员重置密码

系统不发送密码重置邮件，不需要 SMTP 服务。首次创建管理员时，先注册一个普通账户，再由数据库维护者在 MySQL 中执行一次 `UPDATE app_users SET role='admin' WHERE username='你的用户名';`。管理员登录后访问 `/admin/users`，核验用户身份并设置临时密码；重置后目标用户的全部现有会话失效。管理员不能查看用户原密码，临时密码应通过私密渠道交付。

## 模拟撮合数据

默认使用免费 Baostock 历史全市场快照及本地历史规则引擎计算沪深主板、创业板和科创板常规交易日涨跌停价格；按日保存对应日期的未复权行情和涨跌停快照。规则引擎使用当日历史 ST 状态、前收盘价、上市日期及板块规则。科创板、改革后的创业板/主板新股前五个无涨跌幅限制交易日会保存显式 `no_limit` 状态，撮合时校验 OHLC/成交量但不套用涨跌停边界；旧制度新股首个特殊交易日、北交所及状态不确定记录不会伪造涨跌停价格，缺少可信规则时拒绝成交。Tushare `stk_limit` 可作为可选数据源。

手动刷新指定交易日：

```bash
python -m ashare.data.daily_price_limit_cli --trade-date YYYY-MM-DD
```

首次补齐一段历史模拟撮合数据时，可一次回填整个交易日区间（同一 Baostock 会话复用）：

```bash
python -m ashare.data.daily_price_limit_cli --start-date 2020-01-01 --end-date YYYY-MM-DD
```

范围回填会按交易日逐日采集历史涨跌停和同日未复权行情；失败日期会单独汇总，重复执行可幂等更新。日常自动刷新仍由调度器更新最新已完成交易日。

默认免费 Baostock；需要使用 Tushare 时显式指定 `--limit-provider tushare` 并配置对应 Token。自动刷新需要同时启用 `STOCK1_SCHEDULER_ENABLED=true` 和 `STOCK1_PRICE_LIMIT_REFRESH_ENABLED=true`，数据源通过 `STOCK1_PRICE_LIMIT_PROVIDER=baostock`（默认）或 `tushare` 选择。

## Docker Compose 部署

项目使用 Docker Compose 运行；Nginx Proxy Manager 继续负责公网域名、HTTPS、证书和反向代理。

```bash
cp .env.example .env
# 编辑 .env：配置现有 MySQL、Cookie 和 NPM 网络
docker compose -f compose.yaml -f compose.npm.yaml config --quiet
docker compose -f compose.yaml -f compose.npm.yaml build
docker compose -f compose.yaml -f compose.npm.yaml up -d
```

生产部署前先执行 MySQL 初始化脚本。生产应用、scheduler 和历史回测统一连接同一个 MySQL 8 实例；生产环境拒绝 SQLite URL。数据库备份与高可用由所使用的 MySQL 托管服务负责。不要在开发过程中修改正在运行的生产服务、生产容器、Compose、volume 或数据库。

## 验证

主分支 CI 在 Docker 容器内执行 Python 编译、依赖检查和完整测试，并验证：

- MySQL 8 应用运行与健康检查；
- MySQL 8 初始化脚本、schema readiness、注册/登录/密码重置和模拟账户归属；
- Docker 镜像构建、镜像版本标识和非 root 用户；
- API Key 兼容性、API 鉴权与容器健康检查。

V1.2.0 镜像发布流程为手动触发，见 `.github/workflows/publish-v1.2.0-image.yml`。V1.2.1 发布流程保留为历史版本。V1.3.0 镜像发布在完整 CI 对同一 main commit 成功后手动触发，见 `.github/workflows/publish-v1.3.0-image.yml`；部署使用工作流记录的不可变 digest。

## 重要边界

模型输出是历史数据条件下的概率估计，存在样本外误差；不构成收益保证或投资建议。模拟交易仅用于验证策略和账务，不涉及真实资金。


### V1.3.0 MySQL migrations

Use only `scripts/apply_v130_mysql_migrations.sh` as the authoritative V1.3.0 migration runner and ordering source. It requires all 10 V1.2.0/V1.2.1 prerequisite migration records, then applies the 34 V1.3.0 records (0023–0056), skipping already registered migrations and rejecting partial registration. Do not maintain or execute a separate copied filename list; the exact file-to-version mapping and order are defined by the runner.

The isolated MySQL 8 CI validation has applied the chain, repeated it idempotently, and replayed the DDL-heavy migrations. This is isolated-environment evidence only; it does not mean the production database has been migrated. Production execution requires separate explicit approval and a controlled operator-led deployment window.
