# V1.1.0 — Consolidated functional delivery

> **历史版本规划文档，已被当前版本台账取代（2026-12-21）**：本文件描述的 V1.1.0 范围、旧 `work/*` 分支池及旧 CI 触发规则不再是当前执行计划。当前正式版本为 V1.2.0/V1.2.1，范围和验收以 `PROJECT_REQUIREMENTS_AND_STATUS.md` 为准；分支/CI 规则以 `DEVELOPMENT_RULES.md` 为准。

> **Authoritative scope update (2026-12-19):** The project has adopted a two-version strategy. V1.1.0 is the single consolidated functional-delivery version and absorbs the remaining functional scope previously assigned to V2.0.0, including complete backtest, simulation-only order/fill lifecycle, multi-strategy accounting, transaction costs, portfolio/risk functions, corporate-action/T+1 and point-in-time correctness. V1.2.0 is reserved for non-functional optimization: broad performance tuning, concurrency capacity/scaling, advanced security hardening, long-duration stability/soak, capacity checks, comprehensive backup/recovery acceptance and production rollback rehearsal. This update supersedes the older scope/exclusion/sequence statements below wherever they conflict; historical implementation and validation notes remain historical evidence only.
>
> Baseline authentication, secret handling, safe network exposure, container defaults, data/migration integrity, idempotency, race-free concurrency/state transitions, bounded resource use and deterministic/no-lookahead correctness remain mandatory in V1.1.0. Concurrency correctness is not deferred. Preserve existing backup Manifest, backup/restore code, maintenance jobs, configuration and tests; defer only comprehensive recovery acceptance and production rehearsal. No broker integration, real accounts or live orders are included. Do not run CI/full regression until the complete V1.1.0 functional candidate is frozen.

## Release objective

V1.1.0 is the consolidated functional delivery: it completes market-data
automation, research and operations alongside end-to-end historical backtests,
simulation-only order/fill lifecycles, multi-strategy cash/position ledgers,
transaction costs, portfolio risk, corporate-action/T+1 handling and
point-in-time/no-lookahead correctness. It exposes authenticated APIs needed
to execute and inspect these workflows. It does not introduce brokerage
connectivity, real accounts or live order execution.

Development and integration use `main` as the sole integration branch. V1.1.0 parallel work uses a fixed, reusable branch pool; do not create a new branch for every task:

- `work/v1.1.0-market-data`: market refresh, provider integration and data maintenance.
- `work/v1.1.0-scheduler`: scheduler, leases, recovery, operations and alerting.
- `work/v1.1.0-research-api`: data quality, market coverage, factors, strategies, backtest and simulation APIs.
- `work/v1.1.0-ops-release`: deployment configuration, Docker/CI definitions, documentation and release evidence.

Keep these four work branches reusable across the V1.1.0 effort. Before each work batch, synchronize its base with the latest `main` using a normal fast-forward or a reviewed merge; never force-push or rewrite shared history. Keep changes within the module ownership above, avoid concurrent edits to the same files, and submit focused pull requests into `main`. After a pull request is merged, continue from the updated `main` on the same reusable branch. `main` remains the only integration/release source. Keep legacy `dev-1.1.0` as an audit reference only; do not merge its divergent history wholesale. Do not create a standalone formal GitHub Release or final production image tag for this intermediate version.

## Scope

### P0 — required for V1.1.0

1. **Automated market-data maintenance**
   - Safe incremental refresh for active A-share universe.
   - Explicit schedule configuration, idempotent task creation, bounded
     provider retries, lease-based recovery and visible partial-failure state.
   - Preserve manual historical backfill and resume workflows.
2. **Database backup and recovery — excluded from V1.1.0 acceptance**
   - Backup, checksum, restore and isolated-recovery procedures are not release
     acceptance requirements under the authoritative project development
     principles.
   - Existing maintenance code and production data must be preserved; this
     exclusion does not authorize their deletion or modification.
3. **Task scheduler and operations**
   - Single-instance lock, graceful shutdown, missed-run handling, stale-task
     recovery, bounded concurrency and explicit enable/disable controls.
   - Scheduler remains opt-in until production acceptance is complete.
4. **Data-quality coverage and policy**
   - Aggregate pass/fail/other status counts over a bounded date range.
   - Deterministic issue ranking, explicit sample truncation, source and
     adjustment filters, and missing/failed data visibility.
   - Research endpoints must exclude failed-quality bars and disclose
     incomplete coverage rather than silently treating it as complete.

5. **Historical backtest and reproducible research**
   - Complete end-to-end execution, persisted run/experiment metadata, reports,
     checkpoints/resume and deterministic input/version fingerprints.
   - Enforce point-in-time data, signal-date boundaries and no-lookahead rules.
   - Preserve A-share historical trading rules, price limits, T+1, suspensions,
     delisting and corporate-action correctness.
6. **Simulation trading and multi-strategy accounting**
   - Complete simulated order/fill lifecycle, including partial fills,
     cancellation, rejection, expiry, fees, slippage and cash reservation.
   - Reconcile physical portfolio positions against per-strategy cash,
     positions, cost basis, realized P&L, dividend receivables and fees.
   - Provide authenticated execution and query APIs; never connect to brokers,
     real accounts or live order endpoints.
   - Standalone paper accounts are fill-driven and do not apply corporate-
     action entitlements; dividend receivables and corporate-action accounting
     are handled by the historical backtest multi-strategy ledger.

### P1 — included when P0 gates are green

7. **Quantitative research usability**
   - Improve factor/strategy catalog discoverability and response metadata.
   - Preserve point-in-time inputs, signal-date restrictions, deterministic
     ranking, and explicit excluded-symbol/coverage reporting.
   - Persisted research artifacts, if introduced, must be reproducible and
     must not imply an order was submitted.
8. **Monitoring and alerts**
   - Structured operational status for refresh, scheduler and quality.
   - HTTPS webhook alerts for failed/missed jobs, partial refreshes and recovery
     failures.
   - Never log webhook secrets, API keys, account data or full database paths.

## Explicit exclusions

- No brokerage credentials, broker API connections, live orders or access to
  real trading accounts.
- No automatic enabling of the scheduler on the production host.
- No destructive database migration, history deletion or live restore as part
  of CI.

## Intermediate-version acceptance and release policy

V1.1.0 requires consolidated functional acceptance after the complete feature
set is frozen on the exact main candidate SHA. It is not automatically approved
for production deployment; the project-wide production rollout remains subject
to its separate operational and release gates.

### Required gates for every intermediate version

1. Run the blocking Docker-based compile, dependency and in-scope regression
   suite on the exact version candidate commit.
2. Validate Compose/NPM overlay syntax and build the production Docker image.
3. Smoke-test isolated database initialization/migrations, readiness, the
   authenticated research and historical-simulation APIs, the unauthenticated
   401 response, and confirm no broker/live-order capability is exposed.
4. Verify non-root runtime defaults, hardened container settings, secret-safe
   diagnostics and no production-data mutation in CI.
5. Review the version diff, migration compatibility, configuration defaults,
   documentation and known limitations.
6. Merge the accepted candidate to `main` through a reviewed PR; retain the
   version branch and commit evidence for traceability.

During active feature development, continue implementing and committing the
remaining V1.1.0 scope without triggering CI or automated regression. Do not
trigger CI after partial features or ordinary commits. Once all planned V1.1.0
functionality is complete and frozen on `main`, manually trigger the complete
Docker-based compile, dependency, API, backtest, simulation, multi-strategy
accounting and regression gates against the exact candidate SHA. Fix failures
and rerun the required gates before final acceptance. These backtest and
accounting tests are part of V1.1.0 and are not deferred.

### Deferred to one final project-wide release

Do not repeat the following for V1.1.0 or other intermediate versions:

- Create formal GitHub Releases, public release announcements or final release
  notes for each intermediate version.
- Publish version-specific production GHCR tags or perform final image-digest
  and provenance recording.
- Deploy to the production host or perform live NPM/DNS/HTTPS/public-ingress
  acceptance.
- Run production rollback rehearsals, soak/stability tests, resource/disk
  capacity checks or production monitoring acceptance.
- Perform the consolidated backup/checksum/isolated-recovery acceptance.

After all planned versions are complete, perform these items once against the
selected final release candidate, alongside the consolidated production
readiness and operational acceptance. This deferral does not remove existing
backup/recovery code, tests, data or maintenance utilities, and does not
authorize production changes during intermediate acceptance.

## Delivery sequence

1. Data-quality summary and exchange-calendar-based market coverage services/APIs,
   with deterministic bounded aggregation and explicit listing-date eligibility.
2. Coverage and research-consumption semantics; verify failed-quality rows
   cannot leak into factor/strategy calculations.
3. Scheduler configuration, task recovery, refresh-task operational summaries and observability acceptance.
4. Monitoring and alert integration, including secret-safe failure paths.
5. Complete historical backtest execution, point-in-time/no-lookahead checks,
   historical trading rules, fees, slippage and reproducibility.
6. Complete simulation order/fill state transitions and multi-strategy cash,
   position, ledger and portfolio-risk reconciliation.
7. Integrate authenticated single- and multi-strategy execution/query APIs,
   task persistence and result reporting.
8. Freeze the complete V1.1.0 candidate and run consolidated Docker acceptance;
   only then decide whether it is eligible for the project-wide production
   release and deployment.

## Quality gates

- All Python compilation, dependency checks and regression tests execute inside Docker containers; no host-native Python or Windows regression matrix is required.
- New tests cover empty ranges, malformed stored issue JSON, deterministic
  ordering, bounded scans, date/source/adjustment filters and authentication.
- No-lookahead and point-in-time research tests pass.
- Scheduler tests use isolated temporary databases and mocked clocks/providers;
  CI must not contact Baostock or mutate production data.
- All API routes remain authenticated; historical simulation may write only
  task/result metadata and must never write market data or submit live orders.
- Deployment smoke, configuration validation and secret checks pass for each
  intermediate candidate. Production deployment, rollback rehearsal and live
  environment acceptance are reserved for the final project-wide release.

## Version acceptance record

Each intermediate version records its candidate commit, blocking CI result,
focused evidence, remaining limitations and merge result. Formal release
artifacts, production rollout evidence and final image digests are recorded
once in the project-wide final release record. A feature is not called complete
solely because its code or documentation exists.

## Historical implementation record (legacy `dev-1.1.0` branch)

The following implementation increments were originally recorded on the legacy `dev-1.1.0` branch. That branch is not the current development or integration source; review the corresponding changes on `main` before treating any item as integrated:
they are feature-development milestones, not release acceptance:

- Data-quality summary API with bounded issue scanning and deterministic ranking.
- Market coverage now loads the compact stock listing/delisting interval snapshot once per request rather than rescanning the stock master for every trading day; daily bar and quality observations remain date-filtered and bounded by the requested calendar window.
- Exchange-calendar-based market coverage API with listing-interval eligibility,
  missing-symbol samples and failed-quality visibility.
- Read-only operations summary for refresh parent tasks, including bounded
  recent-task metadata and scheduler schedule configuration visibility.
- Refresh operations status separately counts active parent tasks with missing heartbeats and active parent tasks whose heartbeat is at least 120 seconds old; these are diagnostic signals, not proof that a worker is dead or permission to force-recover it.
- Factor and strategy responses now disclose requested/included/excluded symbol
  counts and an explicit data-coverage ratio.
- Research API regression coverage now asserts factor/strategy stale-symbol
  ratios and confirms that failed-quality daily bars are excluded from research
  input loading.
- External backup freshness monitoring verifies the SHA-256 manifest contents
  and filename binding, not merely the presence of a sidecar file.
- Webhook alert delivery now deduplicates identical event/details within a
  configurable bounded cooldown, keeps distinct task failures independent,
  avoids suppressing failed deliveries, and caps in-memory dedupe state.
- Scheduler alert bookkeeping now clears in-flight reservations even when payload
  construction fails; refresh-recovery and scheduled-job failure diagnostics
  expose exception types rather than raw exception messages, avoiding accidental
  disclosure of SQL, provider payloads or filesystem paths in operational output.
- Daily refresh orchestration revalidates the parent lease before any source-registry mutation, before every child group, and immediately before/after resuming an existing child. A stale executor stops before starting subsequent child work or advancing after a resumed child; focused regression tests cover pre-resume and post-resume lease loss.
- Parent refresh event summaries now retain child task identifiers, statuses and
  bounded counters/error counts without persisting raw provider exception text;
  backup completion logs expose filenames rather than absolute storage paths.
- The alert dedupe cooldown is wired through the scheduler Compose environment,
  documented in `.env.example`, and explicitly documented as process-local.
- V1.1.0 scheduler-operations tests are part of the Docker-based blocking
  regression suite; backtest, simulation and multi-strategy accounting coverage
  is included in the consolidated V1.1.0 acceptance gate. Historical maintenance/restore utilities
  remain preserved but are not V1.1.0 release acceptance requirements.
- System status reports whether the configured backup export directory is on a
  different filesystem device from the database volume when that comparison is
  available; this is a warning signal, not proof of off-site independence.
- Restore verification now rejects symlinked backup artifacts and restore targets
  before path resolution, preventing silent path redirection; focused regression
  tests cover both cases.
- Task-lease heartbeat failures now retain only the exception class in internal
  failure diagnostics; database-driver exception text is not propagated into
  lease-loss errors, preventing SQL, connection strings or filesystem paths from
  leaking through downstream task handling. A regression assertion covers this.
- The authenticated collection-task list/detail APIs now report error presence
  without returning raw provider/driver exception text in task metadata, the
  reconstructed state, failed-stage events, or warning/error log messages;
  log-write fallback output also reports exception types only. Regression tests
  verify token-like values and filesystem paths do not escape through the API.
- Added focused factor/strategy API tests proving requested-universe coverage
  uses the normalized unique symbol set, stale symbols are excluded from results,
  and coverage ratios remain correct when callers submit duplicate codes.
- Backup manifest verification rejects dangling sidecar symlinks and enforces the exact one-line digest/two-space/filename format (with at most one standard binary marker), preventing malformed filename prefixes or extra lines from passing integrity checks; regression tests cover both paths.
- A non-destructive `database_admin.py rehearse` command verifies a backup's
  manifest, SQLite integrity, foreign keys and logical SQL-dump equivalence in
  an isolated temporary copy; this is code coverage, not a production restore
  rehearsal or measured recovery-time acceptance.
- Market-refresh quality auditing now streams daily-bar rows in bounded keyset pages (2,000 rows / 500 codes by default) and bulk-loads existing quality identities in conservative 200-key chunks, avoiding a full-history in-memory materialization and per-row lookup queries.
- Historical evidence only: commit `dbfd3be35897875d57506cc07e2526d6d837a6a3` recorded 879 passed, 11 deselected and 2 warnings, with deployment-build and isolated API smoke checks. This is not validation of the current consolidated V1.1.0 candidate; all backtest and accounting tests are now in-scope for its frozen acceptance run.


## Existing restore-rehearsal utility (not a V1.1.0 release gate)

The following documents an existing maintenance utility for operators who independently need it. Running it is not required for V1.1.0 acceptance:

```bash
python database_admin.py rehearse \\
  --backup /path/to/ashare_backup_YYYYMMDD_HHMMSS_xxxxxx.db \\
  --rehearsal-dir /path/to/private/rehearsal-work
```

The command requires the adjacent SHA-256 manifest, copies the backup into a
new temporary directory under the supplied rehearsal directory, verifies the
SQLite integrity and foreign keys, compares deterministic SQL-dump digests of the source and restored copy, and
removes the disposable copy on exit. It does not accept a live database target
and never invokes the production restore operation. This validates the
recovery artifact and copy path; operators must separately document an
application-level recovery exercise and measured recovery time objective.


- Market coverage now reports bar observations that have no matching quality-audit
  record as a separate unverified-quality count and bounded sample. This is
  additive reporting: it does not silently redefine the existing researchable
  metric or change factor/strategy query eligibility.


- SQLite restore preflight rejects symlinked WAL, SHM and rollback-journal
  sidecars (including empty-target and dangling links), and refuses non-empty
  sidecars before creating a pre-restore recovery point. These guards are
  covered by focused tests; they remain unaccepted until the full candidate
  regression executes successfully.


- SQLite restore preflight now also rejects non-regular sidecar objects such as
  FIFOs for WAL, SHM and rollback-journal names; only absent or empty regular
  sidecars are accepted. POSIX FIFO regression coverage is present but awaits
  the frozen-candidate full regression run.


- Scheduler process-lock acquisition refuses symlinks, opens POSIX lock
  candidates with non-blocking/no-follow semantics where available, and checks
  the opened descriptor with `fstat` before changing permissions or locking.
  Only regular files with exactly one hard link are accepted; hard-link aliases,
  FIFOs and other special files are rejected. Focused regression coverage is
  present; final acceptance still requires the frozen-candidate CI run.
- Scheduler lock acquisition also compares the post-open path entry from
  `lstat` with the pinned descriptor identity before permission changes or
  locking. This closes the pre-check/open symlink replacement window on
  platforms without `O_NOFOLLOW`; a focused race regression is present and
  awaits the frozen-candidate CI run.

- Backup manifest verification opens backup databases and SHA-256 manifests as
  pinned regular-file descriptors, rejects symlinks, hard-link aliases and
  special files, then compares the post-open path entry with the descriptor
  identity. This closes the symlink replacement window on platforms without
  `O_NOFOLLOW`; focused race tests cover both artifact types and await the
  frozen-candidate CI run.

## Merged V1.1.0 validation evidence

- Historical release candidate PR #225 was squash-merged into the legacy `dev-1.1.0` branch; this historical merge alone does not establish integration into current `main`.
- Merge commit: `80e6f2479e669b0076c34763bf7f886c2849c5af`.
- PR head `cfdf325462feb22a33fc14f85a5b29ac247e7282` passed CI workflow run #259: 879 passed, 11 deselected, 2 warnings; Docker production-image build and isolated deployment smoke checks passed.
- This was a historical selection policy from the earlier release scope. Backtest and accounting tests are now mandatory V1.1.0 functional coverage and must be included in the consolidated frozen-candidate acceptance run.
- CI #259 validated the PR head before merge. No post-merge workflow-dispatch run is recorded for the squash merge commit.
- Target-host NPM/DNS/HTTPS/public-ingress acceptance and release image-digest recording remain operator-side evidence; they are not claimed complete by CI.
