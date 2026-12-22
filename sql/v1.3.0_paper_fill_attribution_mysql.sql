-- V1.3.0 explicit immutable model attribution on paper orders and fills.
-- Safe to apply repeatedly; legacy tagged rows are backfilled only when their
-- account/run/model identity is unambiguous. Ambiguous rows remain NULL and
-- are surfaced by account reconciliation rather than guessed.

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_orders ADD COLUMN model_version_id BIGINT NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='paper_orders'
   AND column_name='model_version_id'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_orders ADD COLUMN model_comparison_run_id BIGINT NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='paper_orders'
   AND column_name='model_comparison_run_id'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_orders ADD COLUMN model_comparison_role VARCHAR(16) NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='paper_orders'
   AND column_name='model_comparison_role'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_fills ADD COLUMN model_version_id BIGINT NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='paper_fills'
   AND column_name='model_version_id'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_fills ADD COLUMN model_comparison_run_id BIGINT NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='paper_fills'
   AND column_name='model_comparison_run_id'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_fills ADD COLUMN model_comparison_role VARCHAR(16) NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema=DATABASE() AND table_name='paper_fills'
   AND column_name='model_comparison_role'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

-- Backfill paired candidate/incumbent orders from the authoritative account
-- binding. Do not infer ownership from free-form reason text alone.
UPDATE paper_orders o
JOIN ml_stock_pool_paired_comparison_accounts p ON p.account_id=o.account_id
SET o.model_version_id=p.model_version_id,
    o.model_comparison_run_id=p.comparison_run_id,
    o.model_comparison_role=p.role
WHERE o.model_version_id IS NULL
  AND o.reason LIKE CONCAT(
    'stock-pool-pair:',p.comparison_run_id,':',p.role,':',p.model_version_id,';%'
  );

-- Backfill legacy single-candidate shadow orders from the rollout account
-- binding, but only when the persisted reason tag matches that binding.
UPDATE paper_orders o
JOIN ml_stock_pool_rollout_accounts r ON r.account_id=o.account_id
SET o.model_version_id=r.candidate_version_id,
    o.model_comparison_role='candidate'
WHERE o.model_version_id IS NULL
  AND o.reason LIKE CONCAT('stock-pool-model:',r.candidate_version_id,';%');

-- A fill inherits attribution from its immutable parent order. Mismatched
-- pre-existing values are not overwritten; reconciliation will flag them.
UPDATE paper_fills f
JOIN paper_orders o ON o.id=f.order_id AND o.account_id=f.account_id
SET f.model_version_id=o.model_version_id,
    f.model_comparison_run_id=o.model_comparison_run_id,
    f.model_comparison_role=o.model_comparison_role
WHERE f.model_version_id IS NULL
  AND f.model_comparison_run_id IS NULL
  AND f.model_comparison_role IS NULL;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_orders ADD KEY idx_paper_orders_model_attribution (model_comparison_run_id,model_comparison_role,model_version_id)',
  'SELECT 1')
 FROM information_schema.statistics
 WHERE table_schema=DATABASE() AND table_name='paper_orders'
   AND index_name='idx_paper_orders_model_attribution'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_fills ADD KEY idx_paper_fills_model_attribution (model_comparison_run_id,model_comparison_role,model_version_id)',
  'SELECT 1')
 FROM information_schema.statistics
 WHERE table_schema=DATABASE() AND table_name='paper_fills'
   AND index_name='idx_paper_fills_model_attribution'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_orders ADD CONSTRAINT ck_paper_order_model_attribution CHECK ((model_version_id IS NULL AND model_comparison_run_id IS NULL AND model_comparison_role IS NULL) OR (model_version_id IS NOT NULL AND model_version_id > 0 AND model_comparison_role IS NOT NULL AND model_comparison_role IN (''candidate'',''incumbent'') AND ((model_comparison_run_id IS NULL AND model_comparison_role=''candidate'') OR (model_comparison_run_id IS NOT NULL AND model_comparison_run_id > 0))))',
  'SELECT 1')
 FROM information_schema.table_constraints
 WHERE constraint_schema=DATABASE() AND table_name='paper_orders'
   AND constraint_name='ck_paper_order_model_attribution'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

SET @ddl = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE paper_fills ADD CONSTRAINT ck_paper_fill_model_attribution CHECK ((model_version_id IS NULL AND model_comparison_run_id IS NULL AND model_comparison_role IS NULL) OR (model_version_id IS NOT NULL AND model_version_id > 0 AND model_comparison_role IS NOT NULL AND model_comparison_role IN (''candidate'',''incumbent'') AND ((model_comparison_run_id IS NULL AND model_comparison_role=''candidate'') OR (model_comparison_run_id IS NOT NULL AND model_comparison_run_id > 0))))',
  'SELECT 1')
 FROM information_schema.table_constraints
 WHERE constraint_schema=DATABASE() AND table_name='paper_fills'
   AND constraint_name='ck_paper_fill_model_attribution'
);
PREPARE paper_attr_stmt FROM @ddl; EXECUTE paper_attr_stmt; DEALLOCATE PREPARE paper_attr_stmt;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0031_v1_3_0_paper_fill_attribution', REPEAT('0',64));
