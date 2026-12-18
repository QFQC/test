# Stock1 Docker deployment

## First deployment

1. Install Docker Engine/Desktop with the Compose plugin.
2. Copy `.env.example` to `.env`; set `STOCK1_API_KEY` to a unique random secret (at least 32 random bytes). Restrict access to the file.
3. Review `config/config.yaml`; the configured SQLite path must remain under the persistent `/app/data` volume (default: `data/ashare.db`).
4. Initialize the database and apply the versioned migrations before starting the API. Production containers disable import-time schema creation:

   ```powershell
   docker compose build
   docker compose run --rm --no-deps stock1 python -m ashare.database_init
   docker compose run --rm --no-deps stock1 python migrate.py --database data/ashare.db status
   docker compose run --rm --no-deps stock1 python migrate.py --database data/ashare.db apply
   docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python database_admin.py verify --database data/ashare.db
   docker compose -f compose.yaml -f compose.npm.yaml up -d
   docker compose ps
   docker compose logs --tail 100 stock1
   ```

5. Open `http://127.0.0.1:8000/`. Enter the API key in the dashboard.
6. Optional: set `STOCK1_SCHEDULER_ENABLED=true` in `.env` so the dashboard reports the scheduler as configured, then enable the scheduled refresh/backup worker with `docker compose -f compose.yaml -f compose.npm.yaml --profile scheduler up -d`. It runs weekday incremental market refresh at 16:30 Asia/Shanghai and a verified SQLite online backup daily at 02:30. After refreshing the trading calendar, the scheduled market job includes the current date when it is an open trading session; on weekends and holidays it resolves to the latest prior trading session. Manual/history refreshes keep their explicitly requested date range. Configure times, backup retention and bounded Baostock reconnect retries in `.env`. The scheduler uses an OS-level lock in the shared data volume and refuses a second active instance. On startup and then every `STOCK1_RECOVERY_INTERVAL_SECONDS` (default 60, allowed 15–3600), it scans for stale interrupted market-refresh parent tasks and resumes them using their existing task IDs and lease records. Recovery runs with a single concurrent instance and coalesces missed intervals.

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
files for subsequent operations, including upgrades, restarts and backup/restore.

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

```powershell
docker compose -f compose.yaml -f compose.npm.yaml exec stock1 python database_admin.py backup --database data/ashare.db --backup-dir data/backups
```

When the scheduler is enabled, a verified copy and SHA-256 manifest are also exported to the host-mounted backup directory configured by `STOCK1_BACKUP_HOST_DIR` / `STOCK1_BACKUP_EXPORT_DIR`. The latter is the container-side mount path and is mounted at the same location in both API (read-only) and scheduler (read-write) services; if you change it, Compose updates both mount targets together. Point this directory at a separate disk or protected network share for independent recovery; the default `./external-backups` folder is still on the same host and is not off-site disaster recovery. On Linux hosts, create the directory before deployment and grant the container UID 10001 write access (for example, `sudo chown 10001:10001 ./external-backups`). Manual backups created by the CLI remain in the data volume until copied out.

For the V1.0.0 manual-backup workflow, export the online backup from the persistent
volume to the independent host destination explicitly. The API service mounts the
host export directory read-only by design, so do not try to write directly to
`/external-backups` from `docker compose exec stock1`. Instead:

```bash
# 1. Create a verified online backup in the persistent data volume.
docker compose exec stock1 python database_admin.py backup \
  --database data/ashare.db --backup-dir data/backups

# 2. Ensure the host destination exists, then copy both the database and its
#    adjacent .sha256 manifest out of the running API container.
mkdir -p ./external-backups
docker compose -f compose.yaml -f compose.npm.yaml cp stock1:/app/data/backups/. ./external-backups/

# 3. Verify the copied backup manifest on the host.
cd ./external-backups
sha256sum -c ashare_backup_YYYYMMDD_HHMMSS_ffffff.db.sha256
```

Replace the example backup filename with the exact filename printed by the
backup command. Keep the database and its matching `.sha256` file together.
If `STOCK1_BACKUP_HOST_DIR` points to a different host path, use that path as
the `docker compose cp` destination. All commands above already use the Nginx Proxy Manager overlay. Record the destination path, backup filename, checksum
verification result, and timestamp as release evidence. The export folder must
be on a separate protected disk or network share for independent recovery.

For a restore, stop the API service first and, if the scheduler profile is active, stop the scheduler as well. Preserve the current volume externally, then run the explicit restore command against a verified backup with `--confirm`. The restore utility requires an adjacent `.sha256` manifest and verifies its filename and SHA-256 before checking SQLite integrity. For a legacy backup without a manifest, add `--allow-legacy-unverified-backup` only after independently verifying its provenance. Restore refuses to replace a target database that has a non-empty WAL or rollback journal. The host-mounted export directory is available read-only inside the one-off container. The command below uses the default `/external-backups` target; if `STOCK1_BACKUP_EXPORT_DIR` was customized, replace that path with the configured container-side mount target:

```powershell
docker compose -f compose.yaml -f compose.npm.yaml stop stock1
# If the scheduler profile is active:
docker compose -f compose.yaml -f compose.npm.yaml --profile scheduler stop scheduler
docker compose -f compose.yaml -f compose.npm.yaml run --rm --no-deps stock1 python database_admin.py restore --backup /external-backups/ashare_backup_YYYYMMDD_HHMMSS_ffffff.db --database data/ashare.db --confirm
docker compose run --rm --no-deps stock1 python database_admin.py verify --database data/ashare.db
docker compose up -d
# If the scheduler profile was enabled before the restore:
docker compose --profile scheduler up -d
```

Never restore while another process is connected to the database. Follow with integrity and foreign-key verification before restarting.

## Security boundaries

- The HTTP API provides read-only data queries and stateless factor/strategy research calculations. It does not write market data, expose brokerage credentials, place orders, or perform live trading.
- All data endpoints require `X-API-Key`; the application refuses to start if the key is missing or shorter than 32 bytes.
- API request bodies are capped at 256 KiB using both `Content-Length` prechecks and streamed-byte accounting, including chunked requests.
- Production startup also requires all current versioned migrations and the registered bootstrap recovery point; the container does not create tables implicitly.
- Health probes disclose only service/database readiness.
- The container runs as an unprivileged user, drops Linux capabilities, and uses a read-only root filesystem.
- Keep `.env`, database files, backups and task-registry data out of Git.
- Before production use, test the actual host's persistent-volume permissions, backup export, restore procedure, TLS proxy and monitoring.
