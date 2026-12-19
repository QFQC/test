# Stock1 V1.2.0 · A 股量化研究与模拟交易系统

Stock1 提供 A 股行情数据管理、技术指标、市场筛选、历史上涨概率模型、个人自选股、模拟交易和浏览器账户系统。它是研究与模拟交易工具，不连接券商，不提交真实订单，也不保证投资收益。

## V1.2.0 功能

- **普通用户账户**：注册、登录、退出、修改密码、SMTP 邮件找回密码、会话失效与登录失败锁定。
- **股票研究**：MA、EMA、MACD、RSI、CCI、KDJ、布林带、ATR、成交量指标和 OBV。
- **市场筛选**：交易所、行业、价格、涨跌幅、换手率、PE、PB 条件筛选。
- **基本面边界**：当前采集链路提供估值快照和行情数据；营收/利润增长率、ROE、毛利率、资产负债质量等财报指标尚未接入，不会用缺失数据伪造基本面结论。
- **历史模型**：按 1/3/5/10/20 个交易日预测周期训练逻辑回归基线，使用时间顺序划分训练、校准、验证和测试集。
- **概率排名**：按上涨概率、风险等级、交易所和行业筛选，显示主要模型特征贡献。
- **个人自选股**：创建自选列表，添加和移除股票。
- **模拟交易**：多模拟账户、资金存取、限价委托、撤单、历史撮合、T+1、涨跌停、成交量参与率、费用、持仓估值和账户收益。
- **MySQL**：使用已有 MySQL 8.0.16+，不需要新增 MySQL 容器。

## 浏览器入口

- `/register`：创建普通用户账户
- `/login`：登录
- `/forgot-password`：申请密码重置邮件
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
2. 在该数据库中执行 `sql/v1.2.0_init_mysql.sql`。
3. 配置 `.env` 中的 `STOCK1_DATABASE_URL`。
4. 构建并升级应用服务。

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

初始化脚本只创建应用表和版本登记，不创建 MySQL 服务、容器、数据库或数据库账号。它面向空应用数据库，不应直接对包含其他业务表的共享数据库执行。MySQL 模式下不要运行 SQLite 的 `database_init` 或 `migrate.py` 命令。

## 邮件找回密码

需要在 `.env` 中配置 `STOCK1_PUBLIC_URL`、`STOCK1_SMTP_HOST`、`STOCK1_SMTP_FROM`，以及邮件服务需要的 SMTP 账号和密码。重置链接 30 分钟有效且只能使用一次；没有 SMTP 配置时，找回密码功能不可用。

## 模拟撮合数据

模拟撮合使用 Baostock 日线和 Tushare `stk_limit` 涨跌停数据。要使用浏览器中的“执行当日模拟撮合”，需要配置具备 `stk_limit` 权限的 `TUSHARE_TOKEN`，并同时启用 `STOCK1_SCHEDULER_ENABLED=true` 和 `STOCK1_PRICE_LIMIT_REFRESH_ENABLED=true` 以自动采集涨跌停快照；也可按交易日运行 `python -m ashare.data.daily_price_limit_cli --trade-date YYYY-MM-DD --bar-source baostock` 手动补充。没有对应交易日的可信涨跌停快照时，系统会拒绝安全撮合。

## Docker Compose 部署

项目使用 Docker Compose 运行；Nginx Proxy Manager 继续负责公网域名、HTTPS、证书和反向代理。

```bash
cp .env.example .env
# 编辑 .env：配置现有 MySQL、Cookie、SMTP（可选）和 NPM 网络
docker compose -f compose.yaml -f compose.npm.yaml config --quiet
docker compose -f compose.yaml -f compose.npm.yaml build
docker compose -f compose.yaml -f compose.npm.yaml up -d
```

生产部署前先执行 MySQL 初始化脚本。不要在开发过程中修改正在运行的生产服务、生产容器、Compose、volume 或数据库。

## 验证

主分支 CI 在 Docker 容器内执行 Python 编译、依赖检查和完整测试，并验证：

- SQLite 应用运行与健康检查；
- MySQL 8 初始化脚本、schema readiness、注册/登录/密码重置和模拟账户归属；
- Docker 镜像构建、镜像版本标识和非 root 用户；
- API Key 兼容性、API 鉴权与容器健康检查。

V1.2.0 镜像发布流程为手动触发，见 `.github/workflows/publish-v1.2.0-image.yml`。

## 重要边界

模型输出是历史数据条件下的概率估计，存在样本外误差；不构成收益保证或投资建议。模拟交易仅用于验证策略和账务，不涉及真实资金。
