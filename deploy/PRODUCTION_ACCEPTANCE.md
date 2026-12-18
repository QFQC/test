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
| SQLite | Fresh initialization and migrations on an isolated database; backup manifest/hash verification; isolated restore drill; integrity and foreign-key checks |
| API/dashboard | API-key enforcement, request-size limits including chunked bodies, security headers, readiness/liveness, no mutating or broker routes |
| Container/deployment | Compose config validation, production image build, non-root runtime, read-only root, dropped capabilities, Nginx Proxy Manager Compose integration |
| Target host | Persistent-volume ownership, secret handling, NPM/TLS/firewall, verified local backup location and rollback sign-off |
| Regression | Full V1.0.0 in-scope suite executed inside the production Docker image with Python 3.13; deterministic baseline smoke retained; exact release commit and image digest recorded |

The V1.0.0 release does not require the scheduler profile to be enabled. Keep
scheduled jobs disabled until the V1.0.1 operational acceptance below is complete.
Manual market refresh and operator-triggered backup/restore remain available.

The V1.0.0 blocking regression suite excludes only the explicitly deferred
advanced backtest/accounting tests and scheduler-operations tests listed in the
CI workflow. Excluded suites are outside the V1.0 release gate; any defect found
in shared V1 code or the deterministic baseline scenario remains release-blocking. The deterministic
baseline backtest smoke and all shared data, API, migration, recovery, and
deployment tests remain release-blocking. V2 exclusions do not waive a defect
that affects V1 shared code or the baseline scenario.

## V1.0.1 operational acceptance (post-launch)

- Scheduler single-instance lock, graceful shutdown, startup recovery and stale-task recovery under controlled interruption.
- Scheduled market refresh and daily backup, automated backup export, backup freshness checks and production webhook delivery.
- Off-host/off-site backup replication, cloud-storage integration, retention policy and disaster-recovery automation.
- Long-running scheduler/backup soak, log collection, disk-space alerting and rollback rehearsal.
- Market-refresh integration tests for idempotent replay, lease fencing and partial failure.

## V1.1.0 research/data acceptance (post-launch)

- End-to-end factor/strategy API and point-in-time/no-lookahead acceptance.
- Historical valuation/ST snapshot coverage and backfill operational workflow.
- Missing-data coverage, deterministic ranking and data-quality policy acceptance.

## V1.2.0 reliability (post-launch)

- Longer-running recovery/backup drills, performance and database-growth measurements.
- Restore-time objectives, retention and additional provider resilience.

## Explicit V1/V2 scope boundary

V1 prioritizes the non-backtest production capabilities: market-data ingestion and
quality, strategy/factor research APIs, SQLite migration and recovery, dashboard,
scheduler/recovery, observability/alerts, and secure Docker deployment behind the
externally managed Nginx Proxy Manager.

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
python -m pytest -q tests \
  --ignore=tests/test_backtest_bonus_entitlements.py \
  --ignore=tests/test_backtest_broker_contracts.py \
  --ignore=tests/test_backtest_dividend_receivables.py \
  --ignore=tests/test_backtest_engine_account_atomicity.py \
  --ignore=tests/test_backtest_market_events_validation.py \
  --ignore=tests/test_multi_strategy_ledger_validation.py \
  --ignore=tests/test_scheduler_operations.py
```

Run the compile and V1.0.0 in-scope test commands inside the candidate production Docker image. Native Windows validation is not a V1.0 release gate because the supported deployment artifact is Docker. The CI workflow runs on a Linux Docker host only to build and execute the container; application tests run inside the container. Any shared-code or baseline regression remains a release blocker regardless of test-file classification.

Validate the deployment artifacts from the integrated commit:

```bash
STOCK1_API_KEY=ci-only-placeholder-key-with-at-least-32-bytes \
STOCK1_BACKUP_HOST_DIR=./ci-backups docker compose config --quiet
docker build --pull -t stock1:acceptance .
```

Validate both the base Compose file and the Nginx Proxy Manager network overlay. NPM itself,
its certificates, proxy-host configuration, and TLS renewal are managed outside this
repository and are verified on the target host:

```bash
STOCK1_API_KEY=ci-only-placeholder-key-with-at-least-32-bytes \
STOCK1_BACKUP_HOST_DIR=./ci-backups \
STOCK1_PROXY_NETWORK=ci-npm-network \
docker compose -f compose.yaml -f compose.npm.yaml config --quiet
```

## Automated V1.0 acceptance trigger

The isolated V1.0 acceptance workflow runs automatically when a pull request targets `development` and is opened, updated, or reopened. It can also be started manually with `workflow_dispatch` on `development`. A successful PR run validates the proposed commit in CI; it does not replace the separate 2 GB target-host soak, isolated backup-restore rehearsal, or operator sign-off below.

## Target-host checks (must be completed by the deployment operator)

- Confirm persistent volume ownership and permissions for UID/GID 10001.
- Confirm the candidate image uses conservative low-memory runtime defaults (MALLOC_ARENA_MAX=2 and single-threaded BLAS/OpenMP/NumExpr); measure actual resident memory on the target host rather than treating these defaults as a substitute for the required 2 GB historical-refresh soak.
- Verify that factor-calculation and strategy-signal endpoints allow only one concurrent heavy compute request per API process; overlapping requests must fail fast with HTTP 503 and `Retry-After: 5` rather than accumulating pandas workloads in the request thread pool. This is a per-process guard, so keep the production API at one worker unless a separately measured memory budget justifies more.
- On the 2 GB target host, record baseline available RAM and swap, then perform
  a controlled historical-refresh soak against a disposable database copy or
  during an explicitly approved maintenance window. Observe host memory and
  container/process peak RSS throughout; confirm the API remains responsive,
  the database remains healthy, and neither the container nor host is OOM-killed.
  Record peak memory, elapsed time, and disk growth. Do not start a second
  refresh concurrently, and do not interrupt an already-running historical job.
- Confirm `.env` is outside source control and the API key is unique, random,
  at least 32 bytes, and not present in logs or deployment artifacts.
- Confirm the existing Nginx Proxy Manager proxy host targets `stock1:8000` on the shared Docker network; verify its selected certificate, renewal, DNS, firewall, HTTPS redirect and external reachability. NPM owns TLS and reverse-proxy configuration; the project does not run a separate Nginx service.
- Create an online SQLite backup while the service is running; keep the database and matching `.sha256` manifest together in the server-local protected backup directory. Verify the checksum and record the actual filename, path, timestamp and result. A same-host local backup is accepted for V1.0.0 operational backup; it is not protection against host or disk loss.
- Perform a restore rehearsal using a disposable database copy and a separate target path. Verify the checksum, SQLite integrity and foreign keys, and record the output. Do not overwrite the production database or stop/restart the live API or interfere with any running historical collection for this rehearsal.
- Confirm basic service logs, availability and disk-space monitoring, plus a documented manual backup/restore procedure. Automated backup-age alerts and scheduler/task-failure routing remain V1.0.1 post-launch scope.
- Verify the approved production rollback and recovery procedure before accepting traffic. Any production restore that requires stopping services must be separately scheduled and must not interrupt an active historical collection task.

## Safety boundaries

The first release is a research and simulated-backtest system. It must not connect
to a brokerage, submit real orders, or access a production trading account. Do not
use a production database or run live market collection as part of automated CI.
Any live data-source smoke test must use an explicitly approved non-production
environment and must be recorded separately from the isolated software suite.

## Evidence record

For each run, record:

- Integrated `development` commit SHA.
- Candidate Docker image digest, Python version inside the container, and dependency install/check output.
- Docker-container regression summary, including failures and skips.
- Docker image build result and image digest.
- Base Compose and Nginx Proxy Manager overlay validation results; target-host NPM/HTTPS evidence.
- SQLite migration, local backup checksum, isolated restore, integrity and foreign-key results.
- Target-host operator sign-off and unresolved risks.
