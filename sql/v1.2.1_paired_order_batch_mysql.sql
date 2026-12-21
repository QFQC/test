-- Stock1 V1.2.1 paired order batch barrier.
-- One active order batch per comparison run; both role plans must be committed
-- before either side is allowed to execute the next trade date.
SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE ml_stock_pool_paired_comparison_runs ADD COLUMN order_batch_trade_date DATE NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_paired_comparison_runs'
   AND column_name='order_batch_trade_date'
);
PREPARE paired_batch_stmt FROM @ddl; EXECUTE paired_batch_stmt; DEALLOCATE PREPARE paired_batch_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE ml_stock_pool_paired_comparison_runs ADD COLUMN order_batch_status VARCHAR(16) NOT NULL DEFAULT ''none''',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_paired_comparison_runs'
   AND column_name='order_batch_status'
);
PREPARE paired_batch_stmt FROM @ddl; EXECUTE paired_batch_stmt; DEALLOCATE PREPARE paired_batch_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE ml_stock_pool_paired_comparison_runs ADD COLUMN candidate_order_count INT UNSIGNED NOT NULL DEFAULT 0',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_paired_comparison_runs'
   AND column_name='candidate_order_count'
);
PREPARE paired_batch_stmt FROM @ddl; EXECUTE paired_batch_stmt; DEALLOCATE PREPARE paired_batch_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE ml_stock_pool_paired_comparison_runs ADD COLUMN incumbent_order_count INT UNSIGNED NOT NULL DEFAULT 0',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_paired_comparison_runs'
   AND column_name='incumbent_order_count'
);
PREPARE paired_batch_stmt FROM @ddl; EXECUTE paired_batch_stmt; DEALLOCATE PREPARE paired_batch_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE ml_stock_pool_paired_comparison_runs ADD COLUMN candidate_orders_sha256 CHAR(64) NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_paired_comparison_runs'
   AND column_name='candidate_orders_sha256'
);
PREPARE paired_batch_stmt FROM @ddl; EXECUTE paired_batch_stmt; DEALLOCATE PREPARE paired_batch_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE ml_stock_pool_paired_comparison_runs ADD COLUMN incumbent_orders_sha256 CHAR(64) NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_paired_comparison_runs'
   AND column_name='incumbent_orders_sha256'
);
PREPARE paired_batch_stmt FROM @ddl; EXECUTE paired_batch_stmt; DEALLOCATE PREPARE paired_batch_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE ml_stock_pool_paired_comparison_runs ADD CONSTRAINT ck_pair_order_batch_status CHECK (order_batch_status IN (''none'',''preparing'',''staged'',''executed'',''failed''))',
  'SELECT 1')
 FROM information_schema.table_constraints
 WHERE constraint_schema=DATABASE() AND table_name='ml_stock_pool_paired_comparison_runs'
   AND constraint_name='ck_pair_order_batch_status'
);
PREPARE paired_batch_stmt FROM @ddl; EXECUTE paired_batch_stmt; DEALLOCATE PREPARE paired_batch_stmt;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0021_v1_2_1_paired_order_batch', REPEAT('0',64));
