# Stock1 A 股量化研究系统

本仓库是 A 股量化研究与回测项目，包含行情采集、数据质量、策略分析、历史回测、参数优化和研究 API。

## 项目统一工程原则

所有版本统一遵循[项目开发原则](docs/DEVELOPMENT_PRINCIPLES.md)：Docker/Compose 是唯一应用运行环境；Linux Docker 是生产部署目标；Nginx Proxy Manager（NPM）统一管理域名、HTTPS、证书和反向代理；生产服务与正在运行的行情采集任务必须受到保护。旧文档与权威原则冲突时，以权威原则为准。

## 主要模块

| 模块 | 路径 | 作用 |
|---|---|---|
| 数据采集 | ashare/data/ | Baostock 行情、股票主数据、交易日历、采集任务和续采 |
| 数据库模型 | ashare/database.py | SQLite 表结构和 Session |
| 策略 | ashare/strategies/ | 短线、中线、多因子及点时估值质量策略 |
| 因子与指标 | ashare/analysis/ | 因子、技术指标和注册服务 |
| 回测 | ashare/backtest/ | T+1 撮合、费用、风险、公司行为、检查点和报告 |
| 自动化测试 | tests/ | 隔离数据库回归测试 |
| Web/API | ashare/web.py | 研究运维看板、健康检查和研究 API |
| 定时调度 | ashare/scheduler.py | 交易日增量刷新、任务恢复和调度 |
| CI | .github/workflows/ | Docker 容器内编译、依赖检查和回归测试 |

## 唯一支持的运行方式：Docker Compose

项目不支持宿主机原生 Python 安装、运行或测试。Linux/Windows 主机仅负责 Docker/Compose 编排；所有 Python CLI、编译、依赖检查和 pytest 均在容器内执行。

准备 Docker Engine 和 Compose 插件，并创建受保护的 .env 文件：

    cp .env.example .env

设置至少 32 字节的随机 STOCK1_API_KEY。使用 NPM 时，确认 NPM 管理的外部 Docker 网络已存在，并按实际网络名设置 STOCK1_PROXY_NETWORK。

构建并检查 Compose 配置：

    docker compose -f compose.yaml -f compose.npm.yaml config --quiet
    docker compose -f compose.yaml -f compose.npm.yaml build

数据库初始化和迁移属于显式维护操作。仅在隔离的新数据库或经批准的维护窗口中执行；不得在生产运行期间擅自迁移：

    docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python -m ashare.database_init
    docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db status
    docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db apply

在经过授权的部署窗口内启动服务：

    docker compose -f compose.yaml -f compose.npm.yaml up -d

只读检查：

    docker compose -f compose.yaml -f compose.npm.yaml ps
    docker compose -f compose.yaml -f compose.npm.yaml logs --tail 100 stock1
    curl --fail --silent https://stock.wcloude.asia/health/ready

不要在日常检查或开发任务中停止、重启、重建、替换或切换现有生产容器、Compose 项目、网络、卷或服务。任何有中断风险的操作都必须单独评估并取得明确授权。

## NPM 反向代理与 HTTPS

NPM 是唯一的公网入口和 TLS 管理方。项目不维护自带 Nginx 配置、TLS 证书或证书续期方案。

NPM Proxy Host 应将请求转发至共享 Docker 网络中的 stock1:8000，内部协议使用 HTTP；公网域名、HTTPS 证书、续期和 Force SSL 均在 NPM 中管理。NPM 必须原样转发 X-API-Key 请求头。有效 API Key 应通过鉴权，缺失或错误的 Key 应被拒绝。API 不得绕过 NPM 直接暴露于公网。

详细步骤和只读验收要求见 deploy/README.md 与 deploy/PRODUCTION_ACCEPTANCE.md。

## Web/API 能力

浏览器通过 NPM 管理的 HTTPS 域名访问 Web 控制台。/health/live 和 /health/ready 提供探针；业务 API 要求 X-API-Key。策略信号和因子计算用于研究，不提交订单、不连接券商，也不执行真实交易。

主要接口包括股票、数据源、数据质量、行情日期/日线/覆盖、因子计算、策略运行、采集任务、策略/因子目录及回测研究登记查询。API 文档由应用提供。

## 容器内 CLI 示例

以下命令均通过 Docker Compose 在应用容器内执行。请先确认命令的数据库路径、读写影响和目标环境：

    docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python -m ashare.data.market_refresh_cli --help
    docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python -m ashare.data.market_refresh_cli detail TASK_ID
    docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python run_backtest.py --help
    docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python run_backtest_optimization.py --help

市场刷新、历史回补、迁移及其他写入型操作会修改数据库或访问外部数据源，必须由操作者明确批准后执行。不得在生产环境的自动化 CI 中运行真实行情采集。

## CI 与测试

CI Runner 只负责检出代码和 Docker 编排。compileall、pip check、pytest 等项目 Python 命令必须在 Docker 容器内执行；不建立 Windows 原生 Python 回归矩阵。

开发期间不触发 CI 或完整自动化回归；全部功能冻结后统一执行完整 V1.1.0 验收。明确延期的 V2 回测/账务强化不作为 V1.1.0 新功能交付，但暴露共享安全或数据完整性问题时仍必须处理。

## 数据与运维范围

数据库备份、校验和、隔离恢复的最终验收延期到全项目统一发布；现有备份 Manifest、备份/恢复实现、调度维护能力、配置和测试必须保留并持续整合。未经明确授权不得对生产数据库执行备份、恢复或迁移操作。

生产验收重点是 Docker 容器健康状态、NPM 网络连通、HTTPS、X-API-Key 透传、无效 Key 拒绝，以及公网不能绕过 NPM 直接访问 API。所有生产检查优先只读，不得干扰正在运行的行情采集任务。
