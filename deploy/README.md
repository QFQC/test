# Stock1 Docker deployment

## First deployment

1. Install Docker Engine/Desktop with the Compose plugin.
2. Copy `.env.example` to `.env`; set `STOCK1_API_KEY` to a unique random secret (at least 32 random bytes). Restrict access to the file.
3. Review `config/config.yaml`; the configured SQLite path must remain under the persistent `/app/data` volume (default: `data/ashare.db`).
4. Initialize the database and apply the versioned migrations before starting the API. Production containers disable import-time schema creation:

   ```powershell
   docker compose -f compose.yaml -f compose.npm.yaml build
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python -m ashare.database_init
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db status
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python migrate.py --database data/ashare.db apply
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python database_admin.py verify --database data/ashare.db
   docker compose -f compose.yaml -f compose.npm.yaml up -d
   docker compose -f compose.yaml -f compose.npm.yaml ps
   docker compose -f compose.yaml -f compose.npm.yaml logs --tail 100 stock1
   ```

5. Open the configured HTTPS domain in Nginx Proxy Manager (currently `https://stock.wcloude.asia/`). Enter the API key in the dashboard.
6. Keep the scheduler disabled for the V1.0.0 first release. Scheduled refresh, scheduled backup and scheduler recovery are post-launch operational scope; do not set `STOCK1_SCHEDULER_ENABLED=true` or start the scheduler profile during initial production acceptance.

The published port is bound to loopback only. This project does not run or configure its own Nginx/Certbot service. Use the existing Nginx Proxy Manager container as the only reverse proxy and TLS endpoint; do not expose the API directly to the public internet.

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
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python database_admin.py verify --database data/ashare.db
docker compose -f compose.yaml -f compose.npm.yaml up -d
docker compose -f compose.yaml -f compose.npm.yaml ps
docker compose -f compose.yaml -f compose.npm.yaml logs --tail 100 stock1
```

The external network must already exist (it is managed by NPM). The application
remains published only on host loopback by the base Compose file; do not add a
public host binding for port 8000. NPM reaches the API over the shared Docker
network using the service DNS name `stock1`. Keep using the same two Compose
files for subsequent operations, including upgrades and maintenance.

## Failure notifications

The scheduler can send JSON alerts for failed or missed scheduled jobs, failed
market-refresh recovery, startup recovery failures, and failed one-shot
maintenance commands. Configure `STOCK1_ALERT_WEBHOOK_URL` in the protected
`.env` file with an HTTPS endpoint that accepts a JSON POST. The payload
contains the event name, a short message, and non-secret diagnostic identifiers.
The endpoint is never included in logs; redirects are not followed. Delivery
uses a bounded timeout configured by `STOCK1_ALERT_TIMEOUT_SECONDS` (1–15
seconds). If the variable is empty, alerts are disabled and the event remains
visible in structured logs. Validate the webhook with a non-production receiver
before relying on it for production incident routing.

The scheduler also checks exported-backup freshness daily at 09:00 Asia/Shanghai.
It alerts when no export is present, the newest export has no `.sha256` manifest,
or its age exceeds `STOCK1_BACKUP_MAX_AGE_HOURS` (default 36; allowed 1–168).
The check reports manifest presence only; checksum verification remains part of
the backup/restore workflow and is not inferred from the existence of the file.
These scheduler checks are disabled with the scheduler in V1.0.0 and are
post-launch operational scope.

## Operations

For this NPM deployment, keep using both Compose files for every command:

```bash
docker compose -f compose.yaml -f compose.npm.yaml ps
docker compose -f compose.yaml -f compose.npm.yaml restart stock1
docker compose -f compose.yaml -f compose.npm.yaml --profile scheduler ps
docker compose -f compose.yaml -f compose.npm.yaml up -d --build
docker compose -f compose.yaml -f compose.npm.yaml logs -f stock1
```

The API remains loopback-published and is reached externally only through NPM.
Container log rotation is capped at 10 MB × 5 files.

## SQLite backup and restore

Create an online backup while the service is running. The command publishes the verified SQLite file together with an adjacent `.sha256` manifest. Restore requires this checksum manifest by default and verifies both its filename and SHA-256 before checking SQLite integrity. Older backups without a manifest require the explicit `--allow-legacy-unverified-backup` flag and should only be used when their provenance is independently trusted:

```bash
docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python database_admin.py backup --database data/ashare.db --backup-dir data/backups
```

For V1.0.0, keep the verified backup and its matching manifest in the server-local
protected directory. A host-mounted export directory may be used for convenience,
but it may reside on the same server and filesystem. This is accepted for the
first release; it does not protect against loss of the host or its disk. Off-host
replication, cloud storage, retention automation and disaster-recovery workflows
are deferred beyond V1.0.0. When the scheduler is enabled in a later release, it
can export a verified copy and SHA-256 manifest to the host-mounted directory
configured by `STOCK1_BACKUP_HOST_DIR` / `STOCK1_BACKUP_EXPORT_DIR`.

To copy a manual backup from the persistent Docker volume to a host-local
directory and verify it:

```bash
# 1. Create a verified online backup in the persistent data volume.
docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python database_admin.py backup \
  --database data/ashare.db --backup-dir data/backups

# 2. Copy the database and matching manifest to a host-local directory.
mkdir -p ./external-backups
docker compose -f compose.yaml -f compose.npm.yaml cp stock1:/app/data/backups/. ./external-backups/

# 3. Verify the copied backup manifest on the host.
cd ./external-backups
sha256sum -c ashare_backup_YYYYMMDD_HHMMSS_ffffff.db.sha256
```

Replace the example backup filename with the exact filename printed by the
backup command. Keep the database and its matching `.sha256` file together.
Record the local destination path, backup filename, checksum verification
result, and timestamp as release evidence. The `external-backups` name does
not imply that the directory is on a separate disk; confirm its actual path
and filesystem if documenting its storage location.

### Isolated restore rehearsal

Perform the V1.0.0 restore rehearsal against a disposable target database path,
not the production database. This one-off command can run while the API and
historical collection continue operating because it writes only the separate
target file:

```bash
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 \
  python database_admin.py restore \
  --backup /app/data/backups/ashare_backup_YYYYMMDD_HHMMSS_ffffff.db \
  --database data/restore-rehearsal.db --confirm

docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 \
  python database_admin.py verify --database data/restore-rehearsal.db
```

Use the actual verified backup filename and confirm the one-off container can
read the backup path. Record checksum, integrity and foreign-key results. Do not
overwrite the live database or stop/restart the production service for this
isolated rehearsal. Remove the disposable rehearsal database only after its
results have been recorded and only when no process is using it.

### Production restore

A production restore is a separate, potentially disruptive maintenance action.
Never restore while any process is connected to the production database. Schedule
an approved maintenance window, verify that no historical collection task is
running, preserve the current volume and backup, then stop the API (and scheduler
if enabled) before replacing the live database. Do not interrupt an active
historical collection task to perform a restore.

```bash
docker compose -f compose.yaml -f compose.npm.yaml stop stock1
# If the scheduler profile is active:
docker compose -f compose.yaml -f compose.npm.yaml --profile scheduler stop scheduler
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python database_admin.py restore --backup /external-backups/ashare_backup_YYYYMMDD_HHMMSS_ffffff.db --database data/ashare.db --confirm
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python database_admin.py verify --database data/ashare.db
docker compose -f compose.yaml -f compose.npm.yaml up -d
# If the scheduler profile was enabled before the restore:
docker compose -f compose.yaml -f compose.npm.yaml --profile scheduler up -d
```

The restore utility requires an adjacent `.sha256` manifest and verifies its
filename and SHA-256 before checking SQLite integrity. It refuses to replace a
target database that has a non-empty WAL or rollback journal. Follow with
integrity and foreign-key verification before restarting.

## Security boundaries

- The HTTP API provides read-only data queries and stateless factor/strategy research calculations. It does not write market data, expose brokerage credentials, place orders, or perform live trading.
- All data endpoints require `X-API-Key`; the application refuses to start if the key is missing or shorter than 32 bytes.
- API request bodies are capped at 256 KiB using both `Content-Length` prechecks and streamed-byte accounting, including chunked requests.
- Production startup also requires all current versioned migrations and the registered bootstrap recovery point; the container does not create tables implicitly.
- Health probes disclose only service/database readiness.
- The container runs as an unprivileged user, drops Linux capabilities, and uses a read-only root filesystem.
- Keep `.env`, database files, backups and task-registry data out of Git.
- Before production use, test the actual host's persistent-volume permissions, local backup checksum, isolated restore procedure, TLS proxy and basic monitoring.
