# Production acceptance gate

This checklist is the release gate for the first SQLite-based production candidate.
A code commit is not a release approval. Every mandatory item must have recorded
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
| SQLite | Fresh initialization and versioned migrations; database readiness and normal read/write operation |
| API/dashboard | API-key enforcement, request-size limits including chunked bodies, security headers, readiness/liveness, no mutating or broker routes |
| Container/deployment | Compose config validation, production image build, non-root runtime, read-only root, dropped capabilities, Nginx Proxy Manager Compose integration |
| Target host | Persistent-volume ownership, secret handling, NPM/TLS/firewall, resource profile and rollback sign-off |
| Regression | Full V1.0.0 in-scope suite executed inside the production Docker image with Python 3.13; deterministic baseline smoke retained; exact release commit and image digest recorded |

The V1.0.0 release does not require the scheduler profile to be enabled. Keep
scheduled jobs disabled until the V1.0.1 operational acceptance below is complete.
Manual market refresh remains available. Database backup, checksum verification and isolated restore are outside the V1.0.0 project scope.

The V1.0.0 blocking regression suite excludes only the explicitly deferred
advanced backtest/accounting tests and scheduler-operations tests listed in the
CI workflow. Excluded suites are outside the V1.0 release gate; any defect found
in shared V1 code or the deterministic baseline scenario remains release-blocking. The deterministic
baseline backtest smoke and all shared data, API, migration, recovery, and
deployment tests remain release-blocking. V2 exclusions do not waive a defect
that affects V1 shared code or the baseline scenario.

## V1.0.1 operational acceptance (post-launch)

- Scheduler single-instance lock, graceful shutdown, startup recovery and stale-task recovery under controlled interruption.
- Scheduled market refresh and production webhook delivery.
- No SQLite backup, checksum, restore-drill or cloud backup feature is planned in the V1.x scope. Data durability architecture will be addressed as part of the later MySQL migration.
- Long-running scheduler soak, log collection, disk-space alerting and rollback rehearsal.
- Market-refresh integration tests for idempotent replay, lease fencing and partial failure.

## V1.1.0 research/data acceptance (post-launch)

- End-to-end factor/strategy API and point-in-time/no-lookahead acceptance.
- Historical valuation/ST snapshot coverage and backfill operational workflow.
- Missing-data coverage, deterministic ranking and data-quality policy acceptance.

## V1.2.0 reliability (post-launch)

- Performance, database-growth measurements and service recovery behavior.

## Explicit V1/V2 scope boundary

V1.0.0 prioritizes the non-backtest production capabilities: market-data ingestion and
quality, strategy/factor research APIs, SQLite schema lifecycle, dashboard,
manual market-refresh operations, basic service observability, and secure Docker
deployment behind the externally managed Nginx Proxy Manager. Scheduler automation,
scheduled recovery and automated alert routing remain V1.0.1 post-launch scope.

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

Run only after feature work is complete and all accepted changes have been
committed directly to `development`:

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
docker compose config --quiet
docker build --pull -t stock1:acceptance .
```

Validate both the base Compose file and the Nginx Proxy Manager network overlay. NPM itself,
its certificates, proxy-host configuration, and TLS renewal are managed outside this
repository and are verified on the target host:

```bash
STOCK1_API_KEY=ci-only-placeholder-key-with-at-least-32-bytes \
STOCK1_PROXY_NETWORK=ci-npm-network \
docker compose -f compose.yaml -f compose.npm.yaml config --quiet
```

## Automated V1.0 acceptance trigger

The isolated V1.0 acceptance workflow runs automatically whenever a commit is pushed directly to `development`; it can also be started manually with `workflow_dispatch` on `development`. Direct commits to `development` are the standard V1.0.0 development workflow; routine feature/fix branches and pull requests are not required. The push run records evidence for the exact committed source; a successful CI run does not replace the separate 2 GB target-host soak or operator sign-off below.

## Latest automated V1.0.0 candidate evidence

The current validated source is `e6ef458ba90e7a84753dad783a0509d0de21541f`.
The manual full-validation workflow [Run #276](https://github.com/QFQC/test/actions/runs/50420190472)
completed successfully. Its production-image regression suite reported **671 passed,
1 warning**; Compose validation, NPM overlay validation, production image build,
non-root runtime, conservative low-memory defaults, fresh SQLite integrity and
foreign-key checks, API smoke, and candidate evidence upload all passed.

The exact source was published by [Run #275](https://github.com/QFQC/test/actions/runs/50419622071)
as the immutable GHCR candidate:

- Tag: `ghcr.io/qfqc/test:v1.0.0-candidate-e6ef458ba90e7a84753dad783a0509d0de21541f`
- Digest: `sha256:a6fe74a5085fa6edd2cac67e198a223df0895dec06f732b91b9f03b95e35e95f`
- Immutable reference: `ghcr.io/qfqc/test@sha256:a6fe74a5085fa6edd2cac67e198a223df0895dec06f732b91b9f03b95e35e95f`

A subsequent documentation-only commit updates the operator evidence runbook and
does not change this application image. These automated results are software
candidate evidence only. They do not establish target-host volume permissions,
external TCP/81 isolation, cloud security-group correctness, monitoring, rollback
approval, or the deferred 2 GB isolated soak. Production GO remains blocked until
all mandatory operator evidence and the deferred soak are completed and reviewed.

## Target-host checks (must be completed by the deployment operator)

- Confirm persistent volume ownership and permissions for UID/GID 10001.
- Confirm the candidate image uses conservative low-memory runtime defaults (MALLOC_ARENA_MAX=2 and single-threaded BLAS/OpenMP/NumExpr); measure actual resident memory on the target host rather than treating these defaults as a substitute for the required 2 GB historical-refresh soak.
- Verify that factor-calculation and strategy-signal endpoints allow only one concurrent heavy compute request per API process; overlapping requests must fail fast with HTTP 503 and `Retry-After: 5` rather than accumulating pandas workloads in the request thread pool. This is a per-process guard, so keep the production API at one worker unless a separately measured memory budget justifies more.
- On the 2 GB target host, record baseline available RAM and swap, then perform
  a controlled historical-refresh soak against a disposable database copy or
  during an explicitly approved maintenance window. Per the current project decision,
  defer this soak until all planned project versions are complete; retain it as a
  release-acceptance blocker and do not substitute production activity for isolation.
  Observe host memory and
  container/process peak RSS throughout; confirm the API remains responsive,
  the database remains healthy, and neither the container nor host is OOM-killed.
  Record peak memory, elapsed time, and disk growth. Do not start a second
  refresh concurrently, and do not interrupt an already-running historical job.
- Confirm `.env` is outside source control and the API key is unique, random,
  at least 32 bytes, and not present in logs or deployment artifacts.
- Confirm the existing Nginx Proxy Manager proxy host targets `stock1:8000` on the shared Docker network; verify its selected certificate, renewal, DNS, firewall, HTTPS redirect and external reachability. NPM owns TLS and reverse-proxy configuration; the project does not run a separate Nginx service.
- Confirm basic service logs, availability and disk-space monitoring. Scheduler/task-failure routing remains V1.0.1 post-launch scope.
- Verify the approved production rollback and recovery procedure before accepting traffic. 

## Safety boundaries

SQLite is the V1.0.0 storage engine. Database backup, checksum verification, restore rehearsal and data-isolation workflows are intentionally not part of the current project scope. The later MySQL migration must include a separately designed data-durability and recovery architecture before production adoption.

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
- SQLite initialization and migration results.
- Target-host operator sign-off and unresolved risks.
