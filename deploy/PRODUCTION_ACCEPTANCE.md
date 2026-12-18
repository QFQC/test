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

## Mandatory software gates

| Area | Required evidence |
|---|---|
| Existing backtest baseline | One deterministic end-to-end smoke scenario proving the current research workflow still starts and produces a report; no new advanced matching/accounting hardening is a V1 release blocker |
| Market data | Data-quality validation, source identity, duplicate handling, interrupted refresh recovery, lease fencing and idempotent replay |
| Strategy and factors | Factor/indicator suite, point-in-time publication-date checks, missing-data coverage, deterministic ranking and no-lookahead checks |
| SQLite | Migration status/apply against an isolated temporary database; backup manifest/hash verification; restore drill; integrity and foreign-key checks |
| API and dashboard | API-key enforcement, request-size limits including chunked bodies, security headers, readiness/liveness, no mutating or broker routes |
| Scheduler and operations | Single-instance lock, graceful shutdown, stale-task recovery, verified backup job, exported-backup freshness alerts, structured logs and metrics |
| Deployment and security | Compose config validation, production image build, non-root runtime, read-only root, dropped capabilities, Nginx TLS syntax and proxy limits |
| Integration | Full suite on Linux and Windows with Python 3.13; no unreviewed merge conflicts; exact integrated commit recorded |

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

Run only after feature work is complete and all accepted feature branches have
been integrated into `development`:

```bash
python -m pip install -r requirements-dev.txt
python -m pip check
python -m compileall -q ashare
python -m pytest -q tests
```

Run the same compile and test commands on Windows with Python 3.13.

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
  the default same-host directory is not disaster recovery.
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

- Integrated `development` commit SHA.
- Python version, operating system and dependency lock/install output.
- Linux and Windows test summaries, including failures and skips.
- Docker image build result and image digest.
- Compose and Nginx validation results.
- SQLite migration, backup, restore, integrity and foreign-key results.
- Target-host operator sign-off and unresolved risks.
