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
   docker compose run --rm --no-deps stock1 python database_admin.py verify --database data/ashare.db
   docker compose up -d
   docker compose ps
   docker compose logs --tail 100 stock1
   ```

5. Open `http://127.0.0.1:8000/`. Enter the API key in the dashboard.
6. **Post-acceptance only — do not enable during initial deployment.** Keep `STOCK1_SCHEDULER_ENABLED=false` and do not start the scheduler profile until every mandatory V1.1.0 production acceptance gate has passed and a separate operator approval explicitly authorizes activation. Only after that approval, set `STOCK1_SCHEDULER_ENABLED=true` in `.env` and start the worker with `docker compose --profile scheduler up -d`. The setting reports scheduler configuration; it does not prove that a scheduler process is running. Once explicitly approved and enabled, it runs weekday incremental market refresh at 16:30 Asia/Shanghai and a verified SQLite online backup daily at 02:30. After refreshing the trading calendar, the scheduled market job includes the current date when it is an open trading session; on weekends and holidays it resolves to the latest prior trading session. Manual/history refreshes keep their explicitly requested date range. Configure times, backup retention and bounded Baostock reconnect retries in `.env`. The scheduler uses an OS-level lock in the shared data volume and refuses a second active instance. On startup and then every `STOCK1_RECOVERY_INTERVAL_SECONDS` (default 60, allowed 15–3600), it scans for stale interrupted market-refresh parent tasks and resumes them using their existing task IDs and lease records. Recovery runs with a single concurrent instance and coalesces missed intervals. `STOCK1_RECOVERY_BATCH_SIZE` (default 20, allowed 1–500) controls the number of task IDs loaded per database page, not the total number attempted in one pass: keyset pagination continues through the stale-task set with bounded memory and advances past individual failures so an old failing task cannot permanently starve later tasks.

The published port is bound to loopback only. A sample Nginx TLS reverse-proxy configuration is provided at `deploy/nginx/stock1.conf`; replace the example hostname and certificate paths before use. Add network access controls and do not expose the service directly to the public internet.

## Existing Nginx Proxy Manager (Docker)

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
seconds). Identical event/details alerts that were successfully delivered
are suppressed for `STOCK1_ALERT_DEDUPE_SECONDS` seconds (default 300; allowed
30–86400); failed deliveries remain retryable and distinct task failures are not
merged. Dedupe state is process-local and resets on scheduler restart. If the
variable is empty, alerts are disabled and the event remains visible in
structured logs. Validate the webhook with a non-production receiver before
relying on it for production incident routing.

The scheduler also checks exported-backup freshness daily at 09:00 Asia/Shanghai.
It alerts when no export is present, the newest export has no `.sha256` manifest,
or its age exceeds `STOCK1_BACKUP_MAX_AGE_HOURS` (default 36; allowed 1–168).
The check validates the manifest contents, exact backup filename binding and
SHA-256 digest of the newest export; a missing or mismatched manifest is reported
as an incomplete or corrupt backup and triggers an alert. This verifies file
integrity, but does not prove that the export is on an independent physical host
or that a full application restore has succeeded.

## Operations

- Health: `http://127.0.0.1:8000/health/live` and `/health/ready`.
- Restart: `docker compose restart stock1` (and `docker compose restart scheduler` when enabled).
- Scheduler status: `docker compose --profile scheduler ps`.
- Upgrade: back up the data volume, update the source, then `docker compose up -d --build`.
- Logs: `docker compose logs -f stock1` (container log rotation is capped at 10 MB × 5 files).

## SQLite backup and restore

Create an online backup while the service is running. The command publishes the verified SQLite file together with an adjacent `.sha256` manifest. Restore requires this checksum manifest by default and verifies both its filename and SHA-256 before checking SQLite integrity. Older backups without a manifest require the explicit `--allow-legacy-unverified-backup` flag and should only be used when their provenance is independently trusted:

```powershell
docker compose exec stock1 python database_admin.py backup --database data/ashare.db --backup-dir data/backups
```

When the scheduler is enabled, a verified copy and SHA-256 manifest are also exported to the host-mounted backup directory configured by `STOCK1_BACKUP_HOST_DIR` / `STOCK1_BACKUP_EXPORT_DIR`. The latter is the container-side mount path and is mounted at the same location in both API (read-only) and scheduler (read-write) services; if you change it, Compose updates both mount targets together. Point this directory at a separate disk or protected network share for independent recovery; the default `./external-backups` folder is still on the same host and is not off-site disaster recovery. The authenticated system-status API also reports `backup.storage_filesystem_differs_from_database` when it can compare filesystem device IDs; `false` is a warning that the export is on the same filesystem, while `true` is only a filesystem-level signal and does not prove a separate physical host or off-site copy. On Linux hosts, create the directory before deployment and grant the container UID 10001 write access (for example, `sudo chown 10001:10001 ./external-backups`). Manual backups created by the CLI remain in the data volume until copied out.

Before release or a planned restore, run the non-destructive rehearsal against
a verified backup. It validates the SHA-256 manifest, SQLite integrity,
foreign keys and logical contents in a disposable copy, then removes that copy;
it never replaces the live application database:

```bash
docker compose run --rm --no-deps stock1 python database_admin.py rehearse \
  --backup /external-backups/ashare_backup_YYYYMMDD_HHMMSS_ffffff.db \
  --rehearsal-dir /app/data/restore-rehearsals
```

This rehearsal does not measure application downtime or prove that the target
host's external storage is independent; record a separate operator-led restore
exercise and measured recovery time for production acceptance.

For a restore, stop the API service first and, if the scheduler profile is active, stop the scheduler as well. Preserve the current volume externally, then run the explicit restore command against a verified backup with `--confirm`. The restore utility requires an adjacent `.sha256` manifest and verifies its filename and SHA-256 before checking SQLite integrity. For a legacy backup without a manifest, add `--allow-legacy-unverified-backup` only after independently verifying its provenance. Restore refuses to replace a target database that has a non-empty WAL or rollback journal. It also rejects symlinked backup and target paths before resolving them, preventing silent path redirection. The host-mounted export directory is available read-only inside the one-off container. The command below uses the default `/external-backups` target; if `STOCK1_BACKUP_EXPORT_DIR` was customized, replace that path with the configured container-side mount target:

```powershell
docker compose stop stock1
# If the scheduler profile is active:
docker compose --profile scheduler stop scheduler
docker compose run --rm --no-deps stock1 python database_admin.py restore --backup /external-backups/ashare_backup_YYYYMMDD_HHMMSS_ffffff.db --database data/ashare.db --confirm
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
