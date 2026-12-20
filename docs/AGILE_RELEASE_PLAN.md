# Agile release plan

> **历史文档，已被当前项目计划取代（2026-12-21）**：本文件中的 V1.1.0/V1.2.0 两阶段范围、旧工作分支名称和旧 CI 触发时机不再适用。当前版本范围、验收状态与发布顺序以 [`PROJECT_REQUIREMENTS_AND_STATUS.md`](PROJECT_REQUIREMENTS_AND_STATUS.md) 为准；分支、测试与 CI 规则以 [`DEVELOPMENT_RULES.md`](DEVELOPMENT_RULES.md) 为准。当前仅使用 `main` + 最多 8 条 `parallel/<task>` 辅助分支；全部计划功能、代码审查和测试准备完成后才集中触发 CI。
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
- Full historical backtest, simulation order/fill lifecycle and multi-strategy accounting are included in V1.1.0; see the consolidated V1.1.0 release plan.

Items above are not silently considered complete. They remain visible in the follow-up backlog and must not be enabled in production until validated.

## V1.1.0 — consolidated functional delivery

V1.0.1 operational hardening and the former V2 backtest/accounting scope are folded into V1.1.0.

- Automated incremental market-data refresh, bounded retries, task recovery and partial-failure visibility.
- Single-instance scheduler, graceful shutdown, missed-run handling and explicit opt-in controls.
- Data-quality coverage summaries, deterministic issue ranking, missing-data visibility and failed-row exclusion in research.
- Factor/strategy usability improvements with point-in-time and no-lookahead acceptance.
- Structured monitoring, webhook alerts and operational runbooks.
- Docker-only CI and NPM-managed public ingress, HTTPS and reverse proxy.

Database backup, checksum, restore and isolated-recovery procedures are outside the release acceptance scope. Existing code and production data must not be deleted or modified solely because these procedures are excluded from acceptance.

Detailed scope and acceptance criteria: [V1.1.0 release plan](V1_1_0_RELEASE_PLAN.md).

## V1.2.0 — non-functional optimization

- Broad performance tuning, concurrency capacity/scaling and resource/capacity testing.
- Advanced security hardening and long-duration stability/soak acceptance.
- Comprehensive backup/checksum/restore and isolated-recovery acceptance.
- Production rollback rehearsal.

There is no separate V2 feature release train.

## Release operating rules

- `main` is the only integration and release-source branch. Reuse the fixed V1.1.0 work-branch pool; do not create a new branch for each task:
  - `work/v1.1.0-market-data`: market refresh, providers and data maintenance.
  - `work/v1.1.0-scheduler`: scheduler, leases, recovery, operations and alerts.
  - `work/v1.1.0-research-api`: data quality, coverage, research, backtest and simulation APIs.
  - `work/v1.1.0-ops-release`: Docker, deployment configuration, CI definitions and documentation.
- Synchronize a work branch with the latest `main` before each work batch. Keep module ownership separate, submit focused reviewed PRs to `main`, and reuse the same branches after merge. Do not force-push or rewrite shared branch history. Keep legacy `dev-1.1.0` as an audit reference only; do not merge its divergent history wholesale.
- Do not create permanent `dev-<version>` branches or one-off task branches. Track version scope in the release documents and PRs.
- Intermediate versions do not create formal GitHub Releases, final production image tags, public release announcements or production deployments. These are consolidated into one project-wide release after all planned versions are complete.
- Complete all planned V1.1.0 functionality on `main` before manually triggering blocking CI. Do not run CI or automated regression during active development. At feature freeze, manually trigger the consolidated blocking CI run against the exact candidate SHA; if it fails, fix the candidate and rerun the required gates.
- Do not run the scheduler or live data collection against a production database as part of CI.
- A deferred feature is not advertised as available.
- Defer target-host NPM/DNS/HTTPS ingress checks, production rollback/soak/capacity checks and comprehensive backup/checksum/isolated-recovery acceptance to the single final project-wide release. Preserve existing backup/recovery code, configuration, tests and maintenance utilities.
- Do not disrupt existing production containers, Compose projects, networks, volumes or running market-data tasks without explicit approval.
