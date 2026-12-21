-- Stock1 V1.2.1 common market-input fingerprint for paired NAV.
SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE ml_stock_pool_paired_comparison_nav ADD COLUMN market_input_sha256 CHAR(64) NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_paired_comparison_nav'
   AND column_name='market_input_sha256'
);
PREPARE paired_market_input_stmt FROM @ddl;
EXECUTE paired_market_input_stmt;
DEALLOCATE PREPARE paired_market_input_stmt;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0022_v1_2_1_paired_market_input_fingerprint', REPEAT('0',64));
