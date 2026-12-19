# Agile release plan
## Revised delivery strategy — two versions only

The previous V1.1.0 / V1.2.0 / V2.0.0 feature sequencing is superseded by this two-version strategy:

1. **V1.1.0 — consolidated functional delivery.** Complete all remaining product functionality in one version: current market-data automation, scheduler, data quality, research APIs and alerts, plus the previously deferred full backtest workflow, simulation-only order/fill lifecycle, multi-strategy ledger, transaction costs, portfolio/risk functions, corporate-action and T+1 handling, point-in-time/no-lookahead correctness and reproducible research/backtest results. No broker integration, real account access or live orders.
2. **V1.2.0 — non-functional optimization.** After V1.1.0 functional acceptance, handle broad performance tuning, concurrency capacity/scaling, advanced security hardening, long-duration stability/soak, capacity/resource testing, comprehensive backup/checksum/restore and isolated-recovery acceptance, and production rollback rehearsal.

The former V1.2.0 performance/reliability work moves to the new V1.2.0 non-functional phase; the former V2 backtest/simulation/accounting work moves into V1.1.0. Do not maintain a separate V2 feature release train under this plan.

**Mandatory baseline remains in V1.1.0:** authentication/authorization, secret protection, safe network exposure, container safety, data integrity, migration compatibility, idempotency, race-free task/ledger state transitions, bounded queries/resources, deterministic calculations and point-in-time/no-lookahead correctness. Only deeper optimization and capacity/security/stability programs are deferred. Concurrency correctness is functional correctness and cannot be deferred. Existing backup/recovery code, Manifest, configuration, maintenance utilities and tests must be preserved; only comprehensive recovery acceptance and production rollback rehearsal move to V1.2.0. A deferred item is not advertised as complete or production-accepted.

Development continues on the existing main integration line. Freeze the complete V1.1.0 functional candidate before running the consolidated Docker CI/regression gates; then begin V1.2.0 non-functional work as a separate phase. This strategy does not itself authorize production deployment or scheduler activation.

## Delivery decision

Ship a deliberately scoped A-share research service once its release gates pass. Deliver remaining capabilities in independently verifiable iterations.

V1.0.0 is a single-node, self-hosted research service. It is read-only at the API boundary and supports market-data inspection plus stateless factor/strategy research. It is not a brokerage gateway or live-trading system.

## V1.0.0 — first usable release

### Included
- Docker image and Docker Compose deployment with persistent SQLite volume and container hardening.
- API-key-protected read-only data and research endpoints, request limits, health/readiness probes and dashboard.
- Market-data query, quality-report visibility and stateless factor/strategy research.
- Manual operator-triggered market refresh and history repair.
- No brokerage credentials, broker connections, live orders or account access.

### Release blockers
- Docker-based V1.0.0 in-scope regression and source compilation pass.
- Production image builds and Compose configuration validates.
- Fresh isolated database initialization/migration and authenticated API smoke pass.
- API-key enforcement, readiness, no-broker/no-order boundary and non-root runtime verified.
- NPM-to-API routing, HTTPS and external access controls verified by the deployment operator.
- Exact release commit and image digest are recorded.

### Explicitly not required
- Scheduled automation before its dedicated acceptance and explicit activation approval.
- Long-running soak tests and broad historical valuation snapshot backfill.
- Advanced backtest/order/fill and multi-strategy accounting hardening (V2).

Items above are not silently considered complete. They remain visible in the follow-up backlog and must not be enabled in production until validated.

## V1.1.0 — automation and quantitative research operations

V1.0.1 operational hardening is folded into V1.1.0.

- Automated incremental market-data refresh, bounded retries, task recovery and partial-failure visibility.
- Single-instance scheduler, graceful shutdown, missed-run handling and explicit opt-in controls.
- Data-quality coverage summaries, deterministic issue ranking, missing-data visibility and failed-row exclusion in research.
- Factor/strategy usability improvements with point-in-time and no-lookahead acceptance.
- Structured monitoring, webhook alerts and operational runbooks.
- Docker-only CI and NPM-managed public ingress, HTTPS and reverse proxy.

Database backup, checksum, restore and isolated-recovery procedures are outside the release acceptance scope. Existing code and production data must not be deleted or modified solely because these procedures are excluded from acceptance.

Detailed scope and acceptance criteria: [V1.1.0 release plan](V1_1_0_RELEASE_PLAN.md).

## V1.2.0 — scale and reliability

- Longer-running scheduler soak, recovery and operational dashboard improvements.
- Performance and database-growth measurements.
- Additional provider resilience and data reconciliation where evidence shows a need.

## V2 — advanced backtest

- Deep order/fill lifecycle and partial-fill edge cases.
- Multi-strategy cash, positions, cost-basis and equity reconciliation.
- Expanded corporate-action, T+1 and extreme numeric-boundary hardening.

## Release operating rules

- `main` is the only long-lived development, integration and release branch. Work proceeds on short-lived `feature/`, `fix/`, `docs/` and `ci/` branches, each merged back to `main` through a reviewed pull request.
- Do not create permanent `dev-<version>` branches. Track version scope in release documents and PRs; delete short-lived branches only after merge and branch audit.
- Intermediate versions do not create formal GitHub Releases, final production image tags, public release announcements or production deployments. These are consolidated into one project-wide release after all planned versions are complete.
- Complete all planned functionality on the `main` integration line before manually triggering blocking CI. Do not run CI or automated regression during active development. At feature freeze, manually trigger one consolidated blocking CI run against the exact candidate SHA; if it fails, fix the candidate and rerun the required gates.
- Do not run the scheduler or live data collection against a production database as part of CI.
- A deferred feature is not advertised as available.
- Defer target-host NPM/DNS/HTTPS ingress checks, production rollback/soak/capacity checks and consolidated backup/recovery acceptance to the single final project-wide release.
- Do not disrupt existing production containers, Compose projects, networks, volumes or running market-data tasks without explicit approval.
