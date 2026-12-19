# Stock1 Docker / Nginx Proxy Manager deployment

## Deployment model

- Docker Compose is the only supported application runtime. Python commands below run inside application containers; do not install or run the project directly on the host.
- Nginx Proxy Manager (NPM) is the only supported owner of public domains, HTTPS, certificates, renewal and reverse-proxy rules.
- The project does not require or maintain its own Nginx, TLS certificates or certificate-renewal jobs.
- Do not stop, restart, recreate, replace or switch existing production services as part of routine inspection or development. Any deployment/change with interruption risk requires a separately approved maintenance window.

## Initial configuration

1. Install Docker Engine and the Compose plugin.
2. Copy `.env.example` to `.env`; set a unique random `STOCK1_API_KEY` of at least 32 bytes and protect the file.
3. Ensure the NPM-managed external Docker network exists. The default is `nginx-pm_npm-network`; set `STOCK1_PROXY_NETWORK` if the actual network name differs.
4. Confirm the SQLite database path is under the persistent `/app/data` volume.
5. Validate configuration and build the image. The following commands are examples for a planned, explicitly approved deployment; they are not instructions to run against a live service without authorization:

```bash
export STOCK1_VCS_REF="$(git rev-parse HEAD)"
export STOCK1_VERSION=1.1.0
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


Database initialization and migrations are explicit maintenance operations. Before running them against an existing database, review the exact target and migration plan and obtain approval for the maintenance window. Do not run them against the production database during read-only inspection.

## NPM integration

Use the optional `compose.npm.yaml` overlay. It attaches the API service to the existing external NPM network without changing NPM, its certificates or proxy-host configuration.

Configure the NPM Proxy Host:

- Domain: `stock.wcloude.asia`
- Scheme: `http`
- Forward hostname: `stock1`
- Forward port: `8000`
- SSL: select the certificate already managed by NPM and enable Force SSL.

NPM must forward the `X-API-Key` request header unchanged. Do not publish the API port on a public host interface. The base Compose binding is loopback-only; NPM reaches the service through the shared Docker network.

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
- A valid `X-API-Key` reaches the API unchanged and is accepted.
- Missing or invalid API keys are rejected (normally HTTP 401).
- The API is not directly reachable from the public internet by bypassing NPM.
- The API container remains non-root, read-only where configured, and without unnecessary Linux capabilities.
- DNS, certificate selection/renewal and reverse-proxy behavior are managed and inspected in NPM, not by project-owned Nginx assets.

## Scheduler and market-data operations

The scheduler is opt-in and must remain disabled by default. Production activation requires separate explicit approval after final project-wide release acceptance. Read-only status/log inspection is permitted; do not start, stop or restart the scheduler or trigger market refreshes as part of deployment verification.

Market refresh commands can write the configured database and contact Baostock. Execute them only as an explicitly approved data operation after verifying the target database, requested date range and impact. Never use production collection as an automated CI test.

## Alerts

The scheduler can emit structured JSON notifications for scheduled-job and recovery failures. If this capability is enabled after its own acceptance, configure `STOCK1_ALERT_WEBHOOK_URL` in the protected `.env` file and validate it with a non-production receiver. Alert delivery is supplementary; it does not replace service logs and operator monitoring.

Historical price-limit collection is separately opt-in through `STOCK1_PRICE_LIMIT_REFRESH_ENABLED=true`. Configure `TUSHARE_TOKEN` in the protected `.env` file and confirm the account has the required Tushare API permission. Compose passes this credential only to the scheduler service; it is not exposed to the API container. The Docker image includes the optional adapter dependency, but no Tushare requests occur unless the scheduler job is explicitly enabled.

## Security boundaries

- The API is read-only for market data and supports stateless factor/strategy research; it does not connect to brokers or place live orders.
- Business API endpoints require `X-API-Key`; use a unique secret of at least 32 bytes.
- Keep `.env`, database files and task data out of source control.
- Do not expose the API directly to the public internet. NPM is the sole public ingress.
- Do not change production containers, Compose projects, networks, volumes or running collection tasks without explicit authorization.
- Backup, checksum and isolated-restore procedures are outside the current release acceptance scope. Existing data and maintenance code must not be deleted or altered merely because those procedures are not acceptance requirements.
