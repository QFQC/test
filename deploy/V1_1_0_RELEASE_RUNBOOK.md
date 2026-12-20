# Final project-wide production release and rollback runbook

> **已废弃的历史运维手册（2026-12-21）**：本文件包含旧 SQLite 备份/恢复流程及已取消的独立数据库备份交付要求，不适用于当前 MySQL-only 项目。不要执行本文件中的备份、恢复、停止服务或回滚命令。当前部署边界以 `docs/DEVELOPMENT_RULES.md`、`deploy/README.md` 和 `deploy/PRODUCTION_ACCEPTANCE.md` 为准；生产变更仍需单独授权。


This runbook is reserved for the single final project-wide production release after all planned versions are complete. It is not part of V1.1.0 or other intermediate-version acceptance and does not authorize production deployment or scheduler activation by itself.

Intermediate versions use the lightweight gates in `docs/V1_1_0_RELEASE_PLAN.md`: blocking Docker CI, isolated deployment smoke checks, security/configuration review and a reviewed merge to `main`. Do not execute this production runbook for each intermediate version.

## 1. Freeze and identify the candidate

1. Complete all feature work on `main` through reviewed short-lived branches;
   confirm every feature/fix/docs/CI branch is merged and the integration diff is clean.
2. Record the exact frozen `main` candidate SHA. Do not validate a moving branch:
   run the consolidated final Docker, API, database, backup and restore acceptance
   checks against that exact project-wide release candidate. No Windows-native
   Python test matrix is required.
3. Resolve every blocking failure and repeat the affected checks. A prior green
   run for a different SHA is not evidence for this candidate.
4. Keep the frozen candidate on `main`; record the accepted candidate SHA and the final release commit/image evidence after the project-wide GO decision.

## 2. Production preflight

- Obtain an approved maintenance window and confirm that no historical market
  collection or other database-writing task is active. Do not terminate or
  restart an in-progress historical collection task to make the window fit.
- Keep `STOCK1_SCHEDULER_ENABLED=false`; do not enable the scheduler during
  deployment or initial acceptance.
- If validating scheduler lock configuration, ensure the lock path is not a
  symlink, hard link, FIFO or other special file; it must be a private regular
  file with exactly one hard link. Keep the scheduler disabled until the
  separate activation approval is recorded.
- Record the currently deployed image digest, Compose configuration revision,
  database path and persistent volume identity.
- Create a pre-upgrade SQLite online backup and its SHA-256 sidecar. Verify the
  manifest, SQLite integrity and foreign keys before applying any migration.
- Protect both the local backup directory and external export directory so only the service account and explicitly trusted operators can create, replace or delete entries. Retention uses path-based unlink after verifying a pinned snapshot; it assumes the containing directory is not writable by an untrusted principal. If that ownership/permission boundary cannot be guaranteed, disable automatic retention until the directory is remediated.
- Confirm sufficient disk space for the backup, migration and rollback copy.
- Confirm that the external backup destination is a separately protected disk
  or network share. A same-host directory is not disaster recovery.

## 3. Deployment and acceptance

1. Set `STOCK1_IMAGE` to an immutable tag containing the approved candidate SHA (for example `stock1:<candidate-sha>`), then build and deploy that exact image. Use the same value for the API and scheduler services; record the resulting image digest. Do not deploy or roll back using the mutable `stock1:local` default.
2. Apply only the versioned migrations included in that candidate.
3. Verify the database integrity and foreign keys.
4. Start the API with the scheduler still disabled.
5. Verify liveness, readiness, API-key enforcement, read-only research routes,
   dashboard operational status, logs and reverse-proxy/TLS behavior.
6. Inspect the authenticated refresh operations summary. Investigate any active parent task with a missing heartbeat or a heartbeat at least 120 seconds old; do not force-recover it until the owning process and lease state have been independently verified.
7. Complete a non-destructive restore rehearsal against a disposable copy.
8. Record the image digest, database migration state, test evidence and operator
   sign-off in the release evidence record.

Do not enable automated market refresh or backup scheduling until every mandatory
acceptance gate has passed and a separate deployment approval explicitly allows
scheduler activation.

## 4. Rollback decision and sequence

Rollback is required when a blocking readiness, data-integrity, authentication,
research-correctness or deployment check fails and cannot be safely corrected
within the approved window.

1. Keep the scheduler disabled. Do not resume stale tasks or launch a new market
   refresh as part of rollback.
2. Confirm no database writer is active. If a historical collection task is
   still running, do not kill it; coordinate a safe stop and maintenance window.
3. Preserve the failed deployment's database and logs as diagnostic evidence.
   Do not overwrite the only copy.
4. Stop the API and, if present, the scheduler container:

   ```bash
   docker compose stop stock1
   docker compose --profile scheduler stop scheduler
   ```

5. Restore the verified pre-upgrade backup to the application database using the
   documented `database_admin.py restore` command with `--confirm`. The backup
   must have a valid adjacent SHA-256 manifest. Never restore over a database
   that is still open or has a non-empty WAL, SHM or rollback journal; reject
   symlinked sidecars, special files (for example FIFOs), and non-empty sidecars.
6. Run `database_admin.py verify` against the restored database and confirm
   integrity and foreign-key checks pass.
7. Redeploy the previously recorded immutable image digest and prior Compose
   configuration. Do not use a floating `latest` tag as the rollback identity.
8. Start the API only, then verify readiness, authentication and read-only API
   behavior. Keep the scheduler disabled pending a new approval.
9. Record the rollback commit/image digest, backup filename and verification
   output, operator, time and unresolved cause.

If the restore or integrity check fails, do not start the application against the
uncertain database. Preserve all copies and escalate for database recovery.

## 5. Prohibited shortcuts

- Do not merge an unvalidated candidate into `development` and call it released.
- Do not enable the scheduler merely because the application starts successfully.
- Do not run production collection, migrations or restore operations as part of CI.
- Do not delete the pre-upgrade backup until the new release has been accepted
  and the retention policy has preserved the required recovery points.
- Do not treat a different filesystem device number as proof of off-site backup.

- Restore must stage the source backup from a pinned regular-file descriptor
  into a private temporary directory, compare the staged SHA-256 with the
  verified manifest, run SQLite integrity checks on that staged snapshot, and
  copy only from that same staged file. Reopening the original backup path
  after verification is not acceptable because it reintroduces a
  check/use race. The regression test for source-path replacement is included
  in the candidate suite and must pass on the frozen candidate.

- Backup and external-export publication uses same-filesystem hard links
  from a private staging directory. The destination filesystem must support
  hard links; otherwise publication fails closed. After each final link is
  created, the staging link is removed immediately so published artifacts
  return to a single-link state before verification. A process crash in the
  tiny link/unlink interval can leave a staging directory and a multi-link
  artifact; treat that artifact as unverified, preserve it for inspection,
  and do not restore from it until an operator has safely reconciled it.
- Backup creation must place the SQLite destination and checksum manifest
  temporary files inside a private temporary directory on the destination
  filesystem; predictable sibling temporary paths must not be passed to SQLite.
- Restore and restore rehearsal must stage the source from a pinned descriptor,
  compare the staged digest with the manifest, and perform integrity checks and
  copy operations only against that staged snapshot. Restore's SQLite output
  must also be created inside a private temporary directory before atomic
  publication to the target path.
