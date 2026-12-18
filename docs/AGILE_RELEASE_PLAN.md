# Agile release plan

## Delivery decision

Ship a deliberately small **V1.0.0 first production release** as soon as its release gates pass. Do not hold the first release for every capability originally listed under V1. Deliver the remaining work in short, independently verifiable iterations.

V1.0.0 is a single-node, self-hosted A-share research service. It is read-only at the API boundary and supports market-data inspection plus stateless factor/strategy research. It is not a brokerage gateway, live-trading system, or promise of investment returns.

## V1.0.0 — first usable release

### Included
- Production Docker image and Compose deployment, persistent SQLite volume, non-root/read-only container hardening, loopback binding and TLS reverse-proxy pattern.
- Explicit database initialization and versioned migration checks.
- API-key-protected read-only data and research endpoints, request limits, health/readiness probes and basic dashboard.
- Existing market-data query, quality-report visibility and stateless factor/strategy research.
- Manual operator-triggered market refresh and history repair; do not require scheduler automation for the first cut.
- Operator-triggered SQLite backup, manifest/hash verification and restore procedure.
- No brokerage credentials, broker connections, live orders or account access.

### Release blockers
- Linux and Windows Python 3.13 V1.0.0 in-scope regression suites and source compilation pass. The CI workflow lists the deferred V2 backtest/accounting and V1.0.1 scheduler test files explicitly and continues to run them in a separate non-blocking evidence job; shared-code and baseline failures remain blockers.
- Production image builds; Compose and Nginx configuration validate.
- Fresh database initialization/migration and authenticated API startup smoke pass.
- API-key enforcement, readiness, no-broker/no-order boundary and non-root runtime verified.
- Backup/restore against a disposable database copy passes integrity and foreign-key checks.
- Target host confirms persistent-volume permissions, secret handling, TLS/firewall, backup location and rollback.
- Exact release commit and deployment image digest are recorded.

### Explicitly not required to launch V1.0.0
- Scheduled automatic market refresh and scheduled backup execution; keep scheduler disabled until its dedicated acceptance is complete.
- Automatic stale-task recovery under real process termination, alert routing to a production webhook, long-running soak tests and multi-day backup freshness observation.
- Broad historical valuation snapshot backfill or comprehensive coverage of every security/date.
- Advanced backtest/order/fill and multi-strategy accounting hardening (V2).

Items above are not silently considered complete. They remain visible in the follow-up backlog and must not be enabled in production until validated.

## V1.1.0 — automation and quantitative research operations
V1.0.1 is not a separate production milestone; its operational hardening work is
folded into V1.1.0 so the next release has one coherent acceptance gate.

- Automated incremental market-data refresh, bounded retries, task recovery and partial-failure visibility.
- Scheduled SQLite online backups, integrity/checksum verification, retention, external export and restore rehearsal.
- Single-instance scheduler, graceful shutdown, missed-run handling and explicit opt-in controls.
- Data-quality coverage summaries, deterministic issue ranking, missing-data visibility and failed-row exclusion in research.
- Factor/strategy usability improvements with point-in-time and no-lookahead acceptance.
- Structured monitoring, webhook alerts, backup freshness and operational runbooks.

Detailed scope and acceptance criteria: [V1.1.0 release plan](V1_1_0_RELEASE_PLAN.md).

## V1.2.0 — scale and reliability
- Longer-running scheduler/backup soak, recovery drills and operational dashboards.
- Performance, database growth, retention and restore-time objectives.
- Additional provider resilience and data reconciliation where evidence shows a need.

## V2 — advanced backtest
- Deep order/fill lifecycle and partial-fill edge cases.
- Multi-strategy cash, positions, cost-basis and equity reconciliation.
- Expanded corporate-action, T+1 and extreme numeric-boundary hardening.

## Release operating rules
- V1.0.0 work is based on `development`; V1.1.0 work is isolated on `dev-1.1.0` and targets `development` only through a reviewed pull request after acceptance.
- Later version branches use the `dev-<version>` naming convention.
- Each iteration has a narrow scope, focused tests and a mergeable increment.
- Do not run the scheduler or live data collection against a production database as part of CI.
- A feature marked deferred is not advertised as available; a manual procedure is not described as automated.
- Any newly discovered security, data-integrity, migration, backup/restore or broker-boundary defect blocks release regardless of its planned iteration.
