-- Persist the adjustment convention for resumable daily-bar collection tasks.
-- Existing tasks retain the historical qfq default; no market rows are modified.
-- Dynamic DDL makes this migration safe to re-run on MySQL versions without
-- ADD COLUMN IF NOT EXISTS syntax.
SET @stock1_0057_ddl = IF(
    (
        SELECT COUNT(*)
        FROM information_schema.columns
        WHERE table_schema = DATABASE()
          AND table_name = 'collect_tasks'
          AND column_name = 'adjust_type'
    ) = 0,
    'ALTER TABLE collect_tasks ADD COLUMN adjust_type VARCHAR(8) NOT NULL DEFAULT ''qfq'' AFTER source',
    'SELECT 1'
);
PREPARE stock1_0057_stmt FROM @stock1_0057_ddl;
EXECUTE stock1_0057_stmt;
DEALLOCATE PREPARE stock1_0057_stmt;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0057_market_collection_adjust_type', REPEAT('0', 64));
