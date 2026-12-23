# Stock1 Docker / Nginx Proxy Manager deployment

## Deployment model

- Docker Compose is the only supported application runtime. Python commands below run inside application containers; do not install or run the project directly on the host.
- Nginx Proxy Manager (NPM) is the only supported owner of public domains, HTTPS, certificates, renewal and reverse-proxy rules.
- The project does not require or maintain its own Nginx, TLS certificates or certificate-renewal jobs.
- Do not stop, restart, recreate, replace or switch existing production services as part of routine inspection or development. Any deployment/change with interruption risk requires a separately approved maintenance window.

## Initial configuration

1. Install Docker Engine and the Compose plugin.
2. Copy `.env.example` to `.env`; set `STOCK1_DATABASE_URL` to the existing MySQL 8.0.16+ application database and protect the file. `STOCK1_API_KEY` is optional and is retained only for legacy/admin automation; ordinary users sign in with browser accounts.
3. Ensure the NPM-managed external Docker network exists. The default is `nginx-pm_npm-network`; set `STOCK1_PROXY_NETWORK` if the actual network name differs.
4. Keep `STOCK1_DATABASE_AUTO_INIT=false`. The application must not create or migrate the MySQL schema automatically.
5. Validate configuration and build the image. The following commands are examples for a planned, explicitly approved deployment; they are not instructions to run against a live service without authorization:

```bash
export STOCK1_VCS_REF="$(git rev-parse HEAD)"
export STOCK1_VERSION=1.3.0
export STOCK1_CREATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
docker compose -f compose.yaml -f compose.npm.yaml config --quiet
docker compose -f compose.yaml -f compose.npm.yaml build
```

The build records the checked-out Git commit, application version and UTC build
time in OCI image labels. Build from the exact reviewed candidate checkout;
do not leave `STOCK1_VCS_REF=unknown` for a release candidate. Verify the labels
before deployment:

```bash
docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }} {{ index .Config.Labels "org.opencontainers.image.version" }} {{ index .Config.Labels "org.opencontainers.image.created" }}' "${STOCK1_IMAGE:-stock1:local}"
```


V1.3.0 uses the existing MySQL 8 database and does not create a MySQL container, database or user, nor migrate old SQLite business data. For a fresh empty application database, run `sql/v1.2.0_init_mysql.sql` once; for an existing V1.1.0 database, first apply the documented V1.2.0 upgrade and all required V1.2.1 prerequisite migrations. Then use `scripts/apply_v130_mysql_migrations.sh` as the sole authoritative V1.3.0 migration runner. It requires all 10 V1.2.0/V1.2.1 prerequisite migration records, applies the 34 V1.3.0 records numbered 0023–0056 in the runner's canonical order, skips fully registered migrations and rejects partial registration. The V1.2.1 lifecycle prerequisite set includes the candidate-scoped account upgrade; the remaining four migrations cover promotion observations, paired incumbent comparison, paired order-batch recovery and shared market-input fingerprints. Do not copy a separate V1.3.0 SQL filename list into deployment instructions; the exact mapping and order are maintained by the runner and summarized in the repository-root README. Configure the same `STOCK1_DATABASE_URL` for the app and scheduler and keep `STOCK1_DATABASE_AUTO_INIT=false`. These are explicit deployment operations; never run them during read-only inspection or against a live database without approved authorization.

Because V1.3.0 does not migrate old SQLite business data, the newly initialized MySQL database contains schema only. After the upgraded service is running, refresh the security master and industry classification first:

```bash
docker compose -f compose.yaml -f compose.npm.yaml exec -T stock1 \\
  python -m ashare.data.stock_master_cli refresh
```

Then perform the historical market-data load against the new MySQL database before using indicators, screening or ML training. Example (adjust the start date if a shorter history is intended):

```bash
docker compose -f compose.yaml -f compose.npm.yaml exec -T stock1 \
  python -u -m ashare.data.market_refresh_cli create \
  --scope all --mode history \
  --start-date 2020-01-01 \
  --calendar-start-date 2020-01-01
```

This is a data-writing operation and can take substantial time; run it only as part of the planned cutover. It is not performed automatically by the schema script or by application startup.

## NPM integration

Use the optional `compose.npm.yaml` overlay. It attaches the API service to the existing external NPM network without changing NPM, its certificates or proxy-host configuration.

Configure the NPM Proxy Host:

- Domain: `stock.wcloude.asia`
- Scheme: `http`
- Forward hostname: `stock1`
- Forward port: `8000`
- SSL: select the certificate already managed by NPM and enable Force SSL.

NPM must preserve browser cookies (`Cookie` and `Set-Cookie`) for ordinary-user login sessions. `STOCK1_COOKIE_SECURE=true` is required behind HTTPS. `X-API-Key` is optional and should be forwarded only for legacy/admin automation clients. Do not publish the API port on a public host interface. The base Compose binding is loopback-only; NPM reaches the service through the shared Docker network.

Use both Compose files, in this order, for read-only inspection:

```bash
docker compose -f compose.yaml -f compose.npm.yaml ps
docker compose -f compose.yaml -f compose.npm.yaml logs --tail 100 stock1
docker compose -f compose.yaml -f compose.npm.yaml config --quiet
```

## Read-only operational checks

These commands inspect state without restarting or changing services:

```bash
docker compose -f compose.yaml -f compose.npm.yaml ps
docker compose -f compose.yaml -f compose.npm.yaml logs --tail 200 stock1
docker inspect --format '{{.State.Status}} {{.State.Health.Status}}' <container-name>
curl --fail --silent https://stock.wcloude.asia/health/ready
```

Production acceptance must verify:

- Public HTTPS readiness succeeds through NPM.
- NPM forwards to the intended `stock1:8000` service over the shared Docker network.
- Ordinary users can register, log in, access `/research` and `/paper`, and log out using secure browser sessions.
- A valid optional `X-API-Key` reaches legacy/admin API routes and is accepted; missing keys do not block browser-account sign-in.
- Missing or invalid credentials are rejected for protected business APIs (normally HTTP 401).
- The API is not directly reachable from the public internet by bypassing NPM.
- The API container remains non-root, read-only where configured, and without unnecessary Linux capabilities.
- DNS, certificate selection/renewal and reverse-proxy behavior are managed and inspected in NPM, not by project-owned Nginx assets.

## Scheduler and market-data operations

The scheduler is opt-in and must remain disabled by default. Production activation requires separate explicit approval after final project-wide release acceptance. Read-only status/log inspection is permitted; do not start, stop or restart the scheduler or trigger market refreshes as part of deployment verification.

Market refresh commands can write the configured MySQL database and contact Baostock. Paper daily matching uses free Baostock historical price-limit snapshots by default; Tushare is optional and requires an appropriately permitted token. Execute data refresh only as an explicitly approved data operation after verifying the target database, requested date range and impact. Never use production collection as an automated CI test.

### Candidate-model shadow simulation (opt-in)

Automatic candidate-model execution is disabled by default and is not enabled by CI. Only after the complete V1.3.0 software/acceptance gates pass and a separately approved production operation, configure the scheduler with:

```dotenv
STOCK1_PRICE_LIMIT_REFRESH_ENABLED=true
STOCK1_PRICE_LIMIT_PROVIDER=baostock
STOCK1_PRICE_LIMIT_BAR_SOURCE=baostock
STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED=true
STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR=17
STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE=45
STOCK1_MODEL_LIFECYCLE_MONITOR_SECONDS=300
```

Keep the price-limit provider and bar source identical. The execution time must be later than the daily market refresh and price-limit refresh; if fundamental refresh is enabled, execution must also be later than that job. The scheduler validates these constraints and refuses to start the auto-execution job when they are inconsistent. Start the scheduler only through the approved Compose scheduler profile, and bind a dedicated unused simulation account to each candidate before expecting fills. This workflow submits orders only to isolated paper accounts; it has no broker integration and cannot place real-money orders. Keep the flag false until the account bindings, market-data coverage and operational monitoring have been accepted.

## Alerts

The scheduler can emit structured JSON notifications for scheduled-job and recovery failures. If this capability is enabled after its own acceptance, configure `STOCK1_ALERT_WEBHOOK_URL` in the protected `.env` file and validate it with a non-production receiver. Alert delivery is supplementary; it does not replace service logs and operator monitoring.

Historical price-limit collection is separately opt-in through `STOCK1_PRICE_LIMIT_REFRESH_ENABLED=true`. Configure `TUSHARE_TOKEN` in the protected `.env` file and confirm the account has the required Tushare API permission. Compose passes this credential only to the scheduler service; it is not exposed to the API container. The Docker image includes the optional adapter dependency, but no Tushare requests occur unless the scheduler job is explicitly enabled.

## Security boundaries

- The API is read-only for market data and supports stateless factor/strategy research; it does not connect to brokers or place live orders.
- Ordinary browser users authenticate with secure session cookies. `X-API-Key` is optional legacy/admin automation access and does not replace a signed-in user identity for owner-scoped endpoints.
- Keep `.env`, database files and task data out of source control.
- Do not expose the API directly to the public internet. NPM is the sole public ingress.
- Do not change production containers, Compose projects, networks, volumes or running collection tasks without explicit authorization.
- Backup, checksum and isolated-restore procedures are outside the current release acceptance scope. Existing data and maintenance code must not be deleted or altered merely because those procedures are not acceptance requirements.


### 历史版本 V1.2.1 数据库迁移参考

从 V1.2.0 升级到 V1.2.1 时，按以下顺序执行历史迁移；已有 V1.2.1 数据库无需重复执行。V1.3.0 新环境和增量升级请使用仓库根目录 README 所述的 V1.3.0 migration runner。

1. `sql/v1.2.1_model_lifecycle_mysql.sql`
2. `sql/v1.2.1_rollout_nav_mysql.sql`
3. `sql/v1.2.1_rollout_account_source_mysql.sql`
4. `sql/v1.2.1_candidate_scoped_rollout_accounts_mysql.sql`
5. `sql/v1.2.1_promotion_observation_mysql.sql`
6. `sql/v1.2.1_paired_incumbent_comparison_mysql.sql`
7. `sql/v1.2.1_paired_order_batch_mysql.sql`
8. `sql/v1.2.1_paired_market_input_fingerprint_mysql.sql`
