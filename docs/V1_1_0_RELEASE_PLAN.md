# V1.1.0 — Automation and research operations

## Release objective

V1.1.0 turns the V1.0.0 read-only A-share research service into an observable,
recoverable daily research platform. It improves repeatability of data
maintenance and research without introducing brokerage connectivity, real
orders, or production-account access.

Development is isolated on `dev-1.1.0`. Do not commit V1.1.0 work directly to
`development`; integrate only through a reviewed pull request after the
version's release gates pass.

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

### P1 — included when P0 gates are green

5. **Quantitative research usability**
   - Improve factor/strategy catalog discoverability and response metadata.
   - Preserve point-in-time inputs, signal-date restrictions, deterministic
     ranking, and explicit excluded-symbol/coverage reporting.
   - Persisted research artifacts, if introduced, must be reproducible and
     must not imply an order was submitted.
6. **Monitoring and alerts**
   - Structured operational status for refresh, backup, scheduler and quality.
   - HTTPS webhook alerts for failed/missed jobs, partial refreshes, recovery
     failures and stale/missing exported backups.
   - Never log webhook secrets, API keys, account data or full database paths.

## Explicit exclusions

- No brokerage credentials, broker API connections, live orders or access to
  real trading accounts.
- No expansion of deep backtest, order/fill lifecycle, multi-strategy ledger,
  simulated brokerage or portfolio accounting hardening; these remain V2.0.0.
- No automatic enabling of the scheduler on the production host.
- No destructive database migration, history deletion or live restore as part
  of CI.

## Delivery sequence

1. Data-quality summary and exchange-calendar-based market coverage services/APIs,
   with deterministic bounded aggregation and explicit listing-date eligibility.
2. Coverage and research-consumption semantics; verify failed-quality rows
   cannot leak into factor/strategy calculations.
3. Scheduler configuration, task recovery, refresh-task operational summaries and observability acceptance.
4. Scheduled backup, export verification, retention and restore rehearsal.
5. Monitoring and alert integration, including secret-safe failure paths.
6. End-to-end release acceptance, documentation, deployment and rollback
   instructions.

## Quality gates

- All Python compilation, dependency checks and regression tests execute inside Docker containers; no host-native Python or Windows regression matrix is required.
- New tests cover empty ranges, malformed stored issue JSON, deterministic
  ordering, bounded scans, date/source/adjustment filters and authentication.
- No-lookahead and point-in-time research tests pass.
- Scheduler tests use isolated temporary databases and mocked clocks/providers;
  CI must not contact Baostock or mutate production data.
- API routes remain authenticated and read-only.
- Deployment smoke, configuration validation, secret checks and rollback
  rehearsal pass before a production rollout.

## Version acceptance record

Each increment records its branch commit, focused tests, full CI result,
remaining limitations and operational prerequisites. A feature is not called
complete solely because its code or documentation exists.

## Implementation progress (`dev-1.1.0` branch)

The following implementation increments have been committed to `dev-1.1.0`;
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
- V1.1.0 scheduler-operations tests are promoted into the blocking Linux and
  Windows regression suites; only explicitly deferred V2 backtest/accounting
  tests remain non-blocking. The container deployment smoke now runs the
  non-destructive restore-rehearsal command before its disposable restore check.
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
- V1.1.0 full regression remains deferred until feature freeze by request.


## Restore rehearsal operation

Run a non-destructive restore rehearsal against a verified backup before release:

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

- Release candidate PR #225 was squash-merged into `dev-1.1.0`.
- Merge commit: `80e6f2479e669b0076c34763bf7f886c2849c5af`.
- PR head `cfdf325462feb22a33fc14f85a5b29ac247e7282` passed CI workflow run #259: 879 passed, 11 deselected, 2 warnings; Docker production-image build and isolated deployment smoke checks passed.
- The 11 deselected tests include explicitly deferred V2/backtest coverage and maintenance acceptance tests outside the agreed release scope. The separate deferred V2 evidence job is non-blocking by design.
- CI #259 validated the PR head before merge. No post-merge workflow-dispatch run is recorded for the squash merge commit.
- Target-host NPM/DNS/HTTPS/public-ingress acceptance and release image-digest recording remain operator-side evidence; they are not claimed complete by CI.
