# Agile release plan

## Delivery decision

Ship a deliberately small **V1.0.0 first production release** as soon as its release gates pass. Do not hold the first release for every capability originally listed under V1. Deliver remaining work in short, independently verifiable iterations.

V1.0.0 is a single-node, self-hosted A-share research service. It is read-only at the API boundary and supports market-data inspection plus stateless factor/strategy research. It is not a brokerage gateway, live-trading system, or promise of investment returns.

## V1.0.0 — first usable release

### Included
- Production Docker image and Compose deployment, persistent SQLite volume, non-root/read-only container hardening, loopback binding and externally managed Nginx Proxy Manager.
- Explicit database initialization and versioned migration checks.
- API-key-protected read-only data and research endpoints, request limits, health/readiness probes and basic dashboard.
- Existing market-data query, quality-report visibility and stateless factor/strategy research.
- Manual operator-triggered market refresh and history repair; scheduler automation is not required for the first cut.
- No brokerage credentials, broker connections, live orders or account access.

### Release blockers
- V1.0.0 in-scope regression suite and source compilation pass inside the production Docker image with Python 3.13.
- Production image builds; base Compose and Nginx Proxy Manager overlay validate.
- Fresh database initialization/migration and authenticated API startup smoke pass.
- API-key enforcement, readiness, no-broker/no-order boundary and non-root runtime verified.
- Exact release commit and deployment image digest are recorded.

### Explicitly excluded from V1.0.0 release scope
- Production `/app/data` and database-file UID/GID/permission verification.
- Independent external-network TCP/81 reachability and cloud security-group verification.
- Production monitoring, disk-capacity and rollback-process acceptance.
- The 2 GB isolated historical-refresh soak; retain this as a post-version project validation, not a V1.0.0 release gate.

These four items must not block the V1.0.0 software release. Preserve their runbooks for the consolidated operational validation after all planned project versions are complete. Excluding them from V1.0.0 does not authorize production deployment or imply that production-host readiness has been verified.

### Other capabilities not required to launch V1.0.0
- Scheduler automation, scheduled market refresh and automated task recovery.
- Production webhook alert routing and long-running scheduler soak.
- Broad historical valuation snapshot backfill or comprehensive coverage of every security/date.
- Advanced backtest/order/fill and multi-strategy accounting hardening (V2).

SQLite is the current V1.0.0 storage engine. SQLite backup/export, checksum-based backup verification, isolated restore workflows and backup freshness monitoring are not planned V1.0.x deliverables or release gates. Existing legacy utilities may remain in the repository for compatibility, but they are not part of the supported V1 operating procedure and must not be treated as a data-protection guarantee. The later MySQL migration must define and validate its own durability, recovery, access-control and operational-safeguard architecture before production adoption.

## V1.0.1 — operational hardening
- Scheduler single-instance behavior, graceful shutdown, startup and stale-task recovery under controlled interruption.
- Scheduled market refresh, production webhook delivery and scheduler operational acceptance.
- Production host monitoring, log collection, disk-space alerting and rollback rehearsal.
- Market-refresh integration scenarios covering idempotent replay, lease fencing, partial failure and data coverage.
- No SQLite backup scheduler, export, checksum, restore-drill or freshness-monitoring feature is planned.

## V1.1.0 — research and data completeness
- Strategy/factor API end-to-end coverage and point-in-time/no-lookahead acceptance.
- Historical valuation/ST snapshot coverage and backfill operational workflow.
- Data-quality policy and research-consumption semantics, missing-data coverage and deterministic ranking.
- Research usability improvements driven by first-release feedback.

## V1.2.0 — scale and reliability
- Performance, database-growth measurements and service availability/recovery behavior.
- Additional provider resilience and data reconciliation where evidence shows a need.
- MySQL migration design and implementation only when separately prioritized and validated; it must include a complete data-durability and recovery architecture.

## V2 — advanced backtest
- Deep order/fill lifecycle and partial-fill edge cases.
- Multi-strategy cash, positions, cost-basis and equity reconciliation.
- Expanded corporate-action, T+1 and extreme numeric-boundary hardening.

## Release operating rules
- `main` is the sole long-lived development and integration branch for V1.1.0 and all later versions. Parallel `feature/*`, `fix/*`, `docs/*` and `ci/*` branches are allowed; review and merge completed work back to `main`, then produce a branch-cleanup list. Do not force-push or delete unmerged/dependent branches.
- Keep each iteration narrow and verifiable. Code changes receive focused tests; documentation-only changes may be committed directly and subsequent work may continue without waiting for the full regression workflow.
- Do not run the scheduler or live data collection against a production database as part of CI.
- A feature marked deferred is not advertised as available; a manual procedure is not described as automated.
- Security, data-integrity, migration, API-boundary or broker-boundary defects remain release-blocking. SQLite backup/restore is not a V1.0.x deliverable; future MySQL data protection is a separate architecture gate.
