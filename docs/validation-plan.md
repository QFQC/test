# V1.0.0 Validation Plan

## Development and test-efficiency policy

- Implement features in grouped batches; do not run the full regression suite after every small change.
- During implementation, run only tests affected by the changed module, API contract, schema, or deployment configuration.
- Run the complete V1.0.0 regression gate after in-scope feature work is integrated and frozen.
- Reuse successful evidence for an unchanged commit and environment. Repeat a check only when its relevant code, dependency, image, schema, or target environment changes.
- Never describe an unexecuted test or an inspection-only check as passed.

## Supported deployment and validation environment

- The supported application artifact is the production Docker image.
- CI may use a Linux runner as the Docker host, but application compilation and regression tests run inside the production Docker image with Python 3.13.
- Native Windows application testing and standalone native-Linux application testing are not V1.0.0 release gates.
- Validate both the base Docker Compose file and the Nginx Proxy Manager network overlay as deployment artifacts. NPM, certificates and proxy-host settings are external managed infrastructure; validate actual host TLS, persistent-volume permissions and resource behavior separately on the target host.

## V1.0.0 scope

V1.0.0 is a self-hosted, read-only research service. It includes market-data operations, data quality, research APIs/dashboard, SQLite lifecycle, secure Docker deployment, and basic service observability.

- Keep scheduled jobs disabled for first release. Manual market refresh and operator-triggered backup/restore remain available.
- Preserve the existing backtest only as a deterministic research smoke scenario; advanced backtest hardening is not required.
- Do not connect to a brokerage, submit real orders, or access a production trading account.
- V1.0.0 backup scope is server-local: create an online SQLite backup, retain its adjacent SHA-256 manifest in a protected local directory, verify the checksum, and rehearse restore against an isolated disposable database path. A same-host backup is accepted for this release; off-host/off-site replication, cloud storage and disaster-recovery automation are deferred to V1.0.1 or later.
- Do not stop or restart the production service, overwrite the live database, or interfere with an active historical collection task to perform the isolated restore rehearsal.

Explicitly deferred:
- V1.0.1: scheduler automation and long-running operational acceptance, scheduled refresh/backup, automated backup export/age alerts, webhook delivery, off-host/off-site backup replication and extended soak/recovery drills.
- V1.1.x: additional research/data acceptance and enhancements not listed as V1.0.0 mandatory gates.
- V2.0: deep order/fill lifecycle hardening, comprehensive multi-strategy accounting/reconciliation, expanded corporate-action/T+1 edge cases, and advanced backtest execution features.

Deferral does not waive a defect in shared V1 code, data integrity, API security, or the deterministic baseline smoke scenario.

## V1.0.0 automated release gate

Run the in-scope suite inside the candidate production Docker image:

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

The CI Docker gate also validates:
- Docker Compose configuration and production image build.
- Non-root runtime and conservative low-memory numerical defaults.
- Fresh isolated database initialization, backup/restore, and hardened API smoke behavior.
- Nginx Proxy Manager Compose overlay and external-network integration configuration.

A successful pull-request workflow validates the proposed commit in CI. It does not replace target-host acceptance or operator sign-off.

## Target-host acceptance (operator evidence required)

Record evidence for the exact release commit and image digest:

1. **2 GB resource profile:** record baseline available RAM/swap, then perform a controlled historical-refresh soak against a disposable database copy or during an explicitly approved maintenance window. Record host/container peak RSS, elapsed time, and disk growth; confirm API responsiveness, healthy SQLite writes, and no OOM kill. Do not overlap refresh jobs or interrupt an already-running historical collection task.
2. **Persistent storage:** verify volume ownership and permissions for UID/GID 10001.
3. **Secrets and API security:** verify `.env` is outside source control; API key is unique, random, at least 32 bytes, and absent from logs/artifacts; verify unauthorized API requests are rejected.
4. **Network/TLS:** verify DNS, firewall, real certificate chain/renewal, reverse-proxy reachability, and HTTPS from outside the host.
5. **Backup and recovery:** create an online backup on the server, retain the database and matching SHA-256 manifest in the protected local backup directory, and verify the checksum. Rehearse restoration to an isolated disposable database path and record SQLite integrity and foreign-key results. Do not replace the production database or interrupt live collection for this rehearsal. Off-host/off-site copies are not a V1.0.0 release gate.
6. **Monitoring and rollback:** verify service logs and basic availability/resource/disk monitoring, a documented manual backup/restore procedure, and an approved rollback/recovery procedure. Scheduler-specific automated alerts and scheduled operations remain V1.0.1 post-launch scope.

Do not run a target-host soak if it could compete with or interrupt a live historical collection task. Defer it to a safe maintenance window instead.

## Evidence and release decision

The release record must include:
- Integrated `development` commit SHA and candidate Docker image digest.
- Python version and dependency install/check output inside the image.
- Docker-container regression summary, including failures and skips.
- Image build, base/overlay Compose validation, and target-host NPM/HTTPS evidence.
- SQLite migration, local backup checksum, isolated restore, integrity, and foreign-key evidence.
- Target-host resource, volume, TLS, secret, rollback evidence, and operator sign-off.

**GO** only when all mandatory automated and target-host gates have evidence for the same release candidate. A code merge or green CI run alone is not production release approval.
