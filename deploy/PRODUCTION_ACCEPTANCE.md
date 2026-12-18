# Production acceptance gate

This checklist is the release gate for the first SQLite-based production candidate.
A code merge is not a release approval. Every mandatory item must have recorded
evidence from the target Python 3.13 environment and deployment platform.

## Release decision

- **GO** only when every mandatory software gate below passes, the exact release
  commit is identified, the deployment artifact is reproducible, and the operator
  has completed the target-host checks.
- **NO-GO** when any mandatory test is failing, skipped without an approved
  reason, not executed, or lacks evidence.
- Do not mark a check as passed based on source inspection alone.

## V1.0.0 first-release mandatory gates

The first release is intentionally smaller than the full V1 roadmap. The following
must have recorded evidence before the release is exposed to users:

| Area | Required evidence |
|---|---|
| Baseline | Existing deterministic research/backtest smoke scenario passes; no advanced backtest hardening is required |
| Core data/research | Market query and quality-report path; API research queries exclude persisted failed-quality rows; focused strategy/factor and point-in-time checks |
| SQLite | Fresh initialization and migrations on an isolated database; backup manifest/hash verification; restore drill; integrity and foreign-key checks |
| API/dashboard | API-key enforcement, request-size limits including chunked bodies, security headers, readiness/liveness, no mutating or broker routes |
| Container/deployment | Compose config validation, production image build, non-root runtime, read-only root, dropped capabilities, Nginx TLS syntax |
| Target host | Persistent-volume ownership, secret handling, TLS/firewall, independent backup destination and rollback sign-off |
| Regression | Full V1.0.0 in-scope suite on Linux and Windows with Python 3.13; deterministic baseline smoke retained; exact release commit and image digest recorded |

The V1.0.0 release does not require the scheduler profile to be enabled. Keep
scheduled jobs disabled until the V1.0.1 operational acceptance below is complete.
Manual market refresh and operator-triggered backup/restore remain available.

For the original V1.0.0 release, scheduler-operations tests were treated as
post-launch evidence. V1.1.0 promotes scheduler operations into the blocking
Linux and Windows regression suites. Only the explicitly deferred advanced
backtest/accounting tests remain in the separate non-blocking evidence job.
The deterministic baseline backtest smoke and all shared data, API, migration,
recovery, scheduler and deployment tests remain release-blocking. V2 exclusions
do not waive a defect that affects V1 shared code or the baseline scenario.

## V1.1.0 mandatory acceptance (current release candidate)

V1.1.0 combines operational automation with research/data transparency. These
checks are release-blocking for the V1.1.0 candidate; implementation commits or
focused tests alone are not acceptance evidence.

- Scheduler single-instance lock, graceful shutdown, missed-run handling,
  startup recovery and stale-task recovery under controlled interruption.
- Scheduled incremental market refresh with idempotent replay, lease fencing,
  bounded provider retries and visible partial-failure state.
- Scheduled SQLite online backup, integrity/foreign-key verification,
  SHA-256 export-manifest verification, retention and isolated restore rehearsal.
- Confirm sufficient free disk space for the pre-migration backup and the new market-coverage composite indexes; the index build can temporarily increase database storage use.
- Verify local and external backup directories are writable only by the application service account and trusted operators. Automatic retention assumes no untrusted writer can replace directory entries between verification and deletion; disable retention if this boundary cannot be enforced.
- Confirm the export destination is a separately protected disk or network
  share; a same-host directory is not disaster recovery.
- End-to-end factor/strategy API, point-in-time/no-lookahead behavior, failed-
  quality bar exclusion, missing-data coverage and deterministic ranking.
- Historical valuation/ST snapshot coverage and the documented backfill workflow.
- Operational status for refresh, scheduler, backup and quality; webhook failure
  routing, duplicate-alert suppression and secret/path-safe logs.
- Deployment configuration, smoke test, rollback rehearsal and target-host
  operator sign-off. Keep the production scheduler disabled until these gates
  have passed and a deployment window is explicitly approved.

## V1.2.0 reliability (post-launch)

- Longer-running recovery/backup drills, performance and database-growth measurements.
- Measured restore-time objectives, retention tuning and additional provider resilience.

## Explicit V1/V2 scope boundary

V1 prioritizes the non-backtest production capabilities: market-data ingestion and
quality, strategy/factor research APIs, SQLite migration and recovery, dashboard,
scheduler/recovery, observability/alerts, and secure Docker/Nginx deployment.

The existing backtest remains a research-only baseline capability in V1. Only a
small deterministic smoke scenario is a release gate. The following work is
explicitly deferred to V2 and must not block the first release:

- Deep broker/order/fill lifecycle hardening and advanced partial-fill edge cases.
- Comprehensive multi-strategy cash, position, cost-basis and equity reconciliation.
- Expanded corporate-action, T+1 and extreme numeric-boundary hardening.
- New advanced backtest execution/accounting features.

This deferral does not waive regression checks for shared modules, existing
critical safety behavior, or the prohibition on brokerage connectivity and real
orders. Existing automated tests may still run as part of the overall project
regression suite; the deferred work is new feature/hardening scope, not permission
to ignore a discovered release-blocking defect.

## Final software validation commands

First integrate all accepted V1.1.0 feature branches into `dev-1.1.0` and run the complete validation against that exact integration commit. Merge the validated release candidate into `development` only after the V1.1.0 release decision is GO:

```bash
python -m pip install -r requirements-dev.txt
python -m pip check
python -m compileall -q ashare
python -m pytest -q tests \
  --ignore=tests/test_backtest_bonus_entitlements.py \
  --ignore=tests/test_backtest_broker_contracts.py \
  --ignore=tests/test_backtest_dividend_receivables.py \
  --ignore=tests/test_backtest_engine_account_atomicity.py \
  --ignore=tests/test_backtest_market_events_validation.py \
  --ignore=tests/test_multi_strategy_ledger_validation.py
```

Run the same compile and V1.1.0 in-scope test commands on Windows with Python 3.13.
The CI workflow runs only the explicitly deferred V2 backtest/accounting files
in a separate non-blocking evidence job. Scheduler operations are part of the
V1.1.0 blocking suite on both Linux and Windows.

Validate the deployment artifacts from the integrated commit:

```bash
STOCK1_API_KEY=ci-only-placeholder-key-with-at-least-32-bytes \
STOCK1_BACKUP_HOST_DIR=./ci-backups docker compose config --quiet
docker build --pull -t stock1:acceptance .
```

Validate Nginx with a temporary certificate, never a production private key:

```bash
docker run --rm \
  -v "$PWD/deploy/nginx/stock1.conf:/etc/nginx/conf.d/default.conf:ro" \
  -v "/tmp/stock1-nginx-certs:/etc/letsencrypt/live/stock1.example.com:ro" \
  nginx:stable-alpine nginx -t
```

## Target-host checks (must be completed by the deployment operator)

- Confirm persistent volume ownership and permissions for UID/GID 10001.
- Confirm `.env` is outside source control and the API key is unique, random,
  at least 32 bytes, and not present in logs or deployment artifacts.
- Confirm TLS certificate renewal, DNS, firewall and reverse-proxy reachability.
- Confirm the backup export is on a separate protected disk or network share;
  review `backup.storage_filesystem_differs_from_database` as a filesystem-level
  warning only; it does not prove a separate physical host or off-site copy.
  The default same-host directory is not disaster recovery.
- Perform a restore rehearsal using a disposable copy of the target data and
  record the integrity/foreign-key verification output.
- Confirm log collection, disk-space monitoring, backup-age alerting and
  scheduler/task-failure alert routing.
- Verify the approved rollback and recovery procedure before accepting traffic.

## Safety boundaries

The first release is a research and simulated-backtest system. It must not connect
to a brokerage, submit real orders, or access a production trading account. Do not
use a production database or run live market collection as part of automated CI.
Any live data-source smoke test must use an explicitly approved non-production
environment and must be recorded separately from the isolated software suite.

## Evidence record

For each run, record:

- Validated `dev-1.1.0` candidate commit SHA and the corresponding CI run IDs.
- Python version, operating system and dependency lock/install output.
- Linux and Windows test summaries, including failures and skips.
- Docker image build result and image digest.
- Compose and Nginx validation results.
- SQLite migration, backup, restore, integrity and foreign-key results.
- Target-host operator sign-off and unresolved risks.
