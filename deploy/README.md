# Stock1 Docker deployment

## First deployment

1. Install Docker Engine/Desktop with the Compose plugin.
2. Copy `.env.example` to `.env`; set `STOCK1_API_KEY` to a unique random secret (at least 32 random bytes). Restrict access to the file.
3. Review `config/config.yaml`; the configured SQLite path must remain under the persistent `/app/data` volume (default: `data/ashare.db`).
4. Before initialization, identify the exact Compose volume mounted at `/app/data`; verify its owner/permissions are compatible with container UID/GID 10001 and confirm whether it already contains a database. Do not initialize over an existing or unidentified data volume. Preserve existing data and resolve any ownership or database-path uncertainty before proceeding.
5. Initialize the database and apply the versioned migrations before starting the API. Production containers disable import-time schema creation:

   ```powershell
   docker compose -f compose.yaml -f compose.npm.yaml build
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python -m ashare.database_init
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db status
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db apply
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python database_admin.py verify --database data/ashare.db
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python database_admin.py verify --database data/ashare.db
   docker compose -f compose.yaml -f compose.npm.yaml up -d
   docker compose -f compose.yaml -f compose.npm.yaml ps
   docker compose -f compose.yaml -f compose.npm.yaml logs --tail 100 stock1
   ```

5. Open the configured HTTPS domain in Nginx Proxy Manager (currently `https://stock.wcloude.asia/`). Enter the API key in the dashboard.
6. Keep the scheduler disabled for the V1.0.0 first release. Scheduled market refresh and task recovery are post-launch operational scope; do not set `STOCK1_SCHEDULER_ENABLED=true` or start the scheduler profile during initial production acceptance. The scheduler only manages market-refresh jobs; SQLite backup scheduling and backup freshness monitoring are not part of the runtime.

The published port is bound to loopback only. This project does not run or configure its own Nginx/Certbot service. Use the existing Nginx Proxy Manager container as the only reverse proxy and TLS endpoint; do not expose the API directly to the public internet. The standalone `deploy/nginx/stock1.conf` file is a reference template only; it is not used by the supported Compose/NPM deployment and must not be deployed as an additional proxy.

## Required reverse proxy: existing Nginx Proxy Manager (Docker)

When Nginx Proxy Manager runs as a Docker container on the same host, use the
optional `compose.npm.yaml` overlay. It attaches the API container to the
existing external NPM network without changing NPM, its certificates, or its
proxy-host configuration. The default external network name is
`nginx-pm_npm-network`; override it with `STOCK1_PROXY_NETWORK` in the
protected `.env` file if your network has a different name.

For the current NPM network, the proxy host should use:

- Domain: `stock.wcloude.asia`
- Scheme: `http`
- Forward hostname: `stock1`
- Forward port: `8000`
- SSL: select the certificate already configured in NPM; enable Force SSL.

Run every Compose command for this deployment with both files, in this order:

```bash
docker compose -f compose.yaml -f compose.npm.yaml config --quiet
docker compose -f compose.yaml -f compose.npm.yaml build
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python -m ashare.database_init
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db status
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db apply
docker compose -f compose.yaml -f compose.npm.yaml up -d
docker compose -f compose.yaml -f compose.npm.yaml ps
docker compose -f compose.yaml -f compose.npm.yaml logs --tail 100 stock1
```

The external network must already exist (it is managed by NPM). The application
remains published only on host loopback by the base Compose file; do not add a
public host binding for port 8000. NPM reaches the API over the shared Docker
network using the service DNS name `stock1`. Keep using the same two Compose
files for subsequent operations, including upgrades and maintenance.

## V1.0.1 scheduler failure notifications (post-launch)

This capability is not part of the V1.0.0 first-release operating procedure because the scheduler remains disabled. After the V1.0.1 scheduler acceptance is complete, the scheduler can send JSON alerts for failed or missed scheduled jobs,
market-refresh recovery failures, startup recovery failures, and failed
one-shot market-refresh operations. Configure `STOCK1_ALERT_WEBHOOK_URL` in the protected
`.env` file with an HTTPS endpoint that accepts a JSON POST. The payload
contains the event name, a short message, and non-secret diagnostic identifiers.
The endpoint is never included in logs; redirects are not followed. Delivery
uses a bounded timeout configured by `STOCK1_ALERT_TIMEOUT_SECONDS` (1–15
seconds). If the variable is empty, alerts are disabled and the event remains
visible in structured logs. Validate the webhook with a non-production receiver
before relying on it for production incident routing.


## Operations

For routine V1.0.0 operations in this NPM deployment, keep using both Compose
files for every command:

```bash
docker compose -f compose.yaml -f compose.npm.yaml ps
docker compose -f compose.yaml -f compose.npm.yaml restart stock1
docker compose -f compose.yaml -f compose.npm.yaml logs -f stock1
```

The API remains loopback-published and is reached externally only through NPM.
Container log rotation is capped at 10 MB × 5 files.

Do not treat `up -d --build` as a complete upgrade procedure. Before deploying
a new application version, review its release instructions, build the intended
image, inspect the target database's migration status, and apply only the
required versioned migrations during an approved maintenance window before
recreating the service. The V1.0.x deployment does not provide a supported
SQLite backup/restore workflow or a general database rollback guarantee;
application-image rollback must not be assumed to reverse a schema migration.
Keep the scheduler profile disabled throughout V1.0.0 operations.

## Database lifecycle

Initialize the SQLite database and apply the versioned migrations before starting the service. SQLite backup/export, checksum-based backup verification and isolated restore workflows are not planned V1.0.x features or release gates. The legacy `database_admin.py` backup/restore commands remain in the repository for compatibility only; they are not wired into Compose, the scheduler, API or dashboard and are not supported V1.0.x operating procedures. Existing backup files are not touched. A future MySQL migration must define its own durability, recovery, access-control and operational safeguards before adoption.

## Security boundaries

- The HTTP API provides read-only data queries and stateless factor/strategy research calculations. It does not write market data, expose brokerage credentials, place orders, or perform live trading.
- All data endpoints require `X-API-Key`; the application refuses to start if the key is missing or shorter than 32 bytes.
- API request bodies are capped at 256 KiB using both `Content-Length` prechecks and streamed-byte accounting, including chunked requests.
- Production startup also requires all current versioned migrations and the registered bootstrap recovery point; the container does not create tables implicitly.
- Health probes disclose only service/database readiness.
- The container runs as an unprivileged user, drops Linux capabilities, and uses a read-only root filesystem.
- Keep `.env`, database files and task-registry data out of Git.
- Before production use, test the actual host's persistent-volume permissions, TLS proxy and basic monitoring.
