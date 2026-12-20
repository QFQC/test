-- Idempotent compatibility migration for development databases that already
-- applied the earlier V1.2.1 account-binding table before source metadata existed.
SET @stock1_add_market_source = IF(
  (SELECT COUNT(*) FROM information_schema.columns
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_rollout_accounts'
     AND column_name='market_source') = 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts ADD COLUMN market_source VARCHAR(30) NOT NULL DEFAULT ''baostock''',
  'SELECT 1'
);
PREPARE stock1_market_source_stmt FROM @stock1_add_market_source;
EXECUTE stock1_market_source_stmt;
DEALLOCATE PREPARE stock1_market_source_stmt;

SET @stock1_add_adjust_type = IF(
  (SELECT COUNT(*) FROM information_schema.columns
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_rollout_accounts'
     AND column_name='adjust_type') = 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts ADD COLUMN adjust_type VARCHAR(10) NOT NULL DEFAULT ''qfq''',
  'SELECT 1'
);
PREPARE stock1_adjust_type_stmt FROM @stock1_add_adjust_type;
EXECUTE stock1_adjust_type_stmt;
DEALLOCATE PREPARE stock1_adjust_type_stmt;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0017_v1_2_1_rollout_account_source', REPEAT('0',64));
