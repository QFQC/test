-- Persist the adjustment convention for resumable daily-bar collection tasks.
-- Existing tasks retain the historical qfq default; no market rows are modified.
ALTER TABLE collect_tasks
    ADD COLUMN IF NOT EXISTS adjust_type VARCHAR(8) NOT NULL DEFAULT 'qfq'
    AFTER source;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0057_market_collection_adjust_type', REPEAT('0', 64));
