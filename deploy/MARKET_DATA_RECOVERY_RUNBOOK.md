# Market Data Recovery Release Runbook

## Scope

This release repairs the existing market-data collection path without replacing the production database or changing user/business records.

It adds:
- Persisted collection-task adjustment type (qfq, hfq, none), defaulting existing tasks to qfq.
- Separate incremental watermarks for each adjustment type.
- A scheduled raw (none) refresh before the model-input (qfq) refresh.
- Three benchmark-index daily bars in the raw refresh plan.
- Safe deferral of later collection groups while Baostock is unavailable or cooling down.
- Durable failure details and downstream quality-audit replay after a resumed daily collection.

A first incremental collection without an explicitly supplied start date, for any adjustment type and for benchmark indices, starts at the latest planned trading day. It does not trigger a historical backfill. Historical collection remains a separate, explicitly authorized operation.

## Production database migration

The MySQL migration is additive. It adds only collect_tasks.adjust_type VARCHAR(8) NOT NULL DEFAULT 'qfq' and registers migration 0057_market_collection_adjust_type. It does not update or delete rows in daily_bars, data_quality, user tables, or paper-trading tables.

Do not apply this migration until the production migration window is explicitly approved.

Use the existing protected MySQL client defaults file; do not put database credentials in shell history or command arguments. From the repository root, set the existing MYSQL_DATABASE and MYSQL_DEFAULTS_EXTRA_FILE environment variables, then run:

```bash
STOCK1_MIGRATION_CONFIRM=apply-0057 bash scripts/apply_0057_market_collection_mysql_migration.sh
```

The script refuses to run without the explicit confirmation value, validates the existing collect_tasks table and protected credential-file permissions, and verifies both the new column and migration registry entry.

The application readiness check requires migration 0057_market_collection_adjust_type; deploy the application only after the migration has been approved and verified. Do not rerun the V1.3.0 migration batch.

## Deployment and acceptance

1. Build and publish from the sole formal branch main; do not create a release or bug-fix branch.
2. Apply migration 0057 only after explicit production approval.
3. Deploy the published image using the established deployment procedure. Keep the existing production MySQL database and all Docker volumes.
4. Confirm Web and Scheduler readiness. Do not start an additional Web service on the collector host.
5. Let the already-authorized daily Scheduler B job run at its configured time. It runs none first, then qfq if Baostock remains available.
6. Verify collection-task adjustment types, latest daily-bar coverage, DataQuality results, and the three index codes: sh000001, sz399001, sz399006.

Do not run a one-shot collection, history-mode plan, historical backfill, manual provider request, database reset, volume deletion, or restore as part of this release without separate explicit authorization.

## Rollback boundary

If application rollback is required, restore the previously published application image while retaining the additive 0057 schema. Do not drop the new column or remove its migration registry entry; the older application can ignore the additional column.
