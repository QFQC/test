-- Candidate-scoped paper-account bindings preserve each rollout's NAV evidence
-- and allow later model candidates to use fresh dedicated simulation accounts.
SET @stock1_add_binding_id = IF(
  (SELECT COUNT(*) FROM information_schema.columns
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_rollout_accounts'
     AND column_name='id') = 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts ADD COLUMN id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT UNIQUE FIRST',
  'SELECT 1'
);
PREPARE stock1_add_binding_id_stmt FROM @stock1_add_binding_id;
EXECUTE stock1_add_binding_id_stmt;
DEALLOCATE PREPARE stock1_add_binding_id_stmt;

SET @stock1_add_candidate_id = IF(
  (SELECT COUNT(*) FROM information_schema.columns
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_rollout_accounts'
     AND column_name='candidate_version_id') = 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts ADD COLUMN candidate_version_id BIGINT UNSIGNED NULL AFTER horizon_days',
  'SELECT 1'
);
PREPARE stock1_add_candidate_id_stmt FROM @stock1_add_candidate_id;
EXECUTE stock1_add_candidate_id_stmt;
DEALLOCATE PREPARE stock1_add_candidate_id_stmt;

UPDATE ml_stock_pool_rollout_accounts b
JOIN ml_stock_pool_model_lifecycle l
  ON l.owner_id=b.owner_id AND l.pool_id=b.pool_id AND l.horizon_days=b.horizon_days
SET b.candidate_version_id=COALESCE(
  b.candidate_version_id,
  (SELECT MAX(n.candidate_version_id)
   FROM ml_stock_pool_rollout_nav_snapshots n
   WHERE n.owner_id=b.owner_id AND n.pool_id=b.pool_id
     AND n.horizon_days=b.horizon_days AND n.account_id=b.account_id),
  (SELECT a.to_version_id
   FROM ml_stock_pool_model_audit a
   WHERE a.owner_id=b.owner_id AND a.pool_id=b.pool_id
     AND a.horizon_days=b.horizon_days AND a.action='shadow_started'
     AND a.created_at<=b.created_at
   ORDER BY a.created_at DESC,a.id DESC LIMIT 1),
  l.candidate_version_id,l.champion_version_id,l.previous_version_id
)
WHERE b.candidate_version_id IS NULL;

SET @stock1_drop_legacy_account_unique = IF(
  (SELECT COUNT(*) FROM information_schema.statistics
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_rollout_accounts'
     AND index_name='uq_pool_rollout_account') > 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts DROP INDEX uq_pool_rollout_account',
  'SELECT 1'
);
PREPARE stock1_drop_legacy_account_unique_stmt FROM @stock1_drop_legacy_account_unique;
EXECUTE stock1_drop_legacy_account_unique_stmt;
DEALLOCATE PREPARE stock1_drop_legacy_account_unique_stmt;

-- Older releases allowed a dedicated account to be rebound after a rollout
-- with no orders/fills. Preserve every candidate represented in its NAV history.
INSERT INTO ml_stock_pool_rollout_accounts
  (owner_id,pool_id,horizon_days,candidate_version_id,account_id,
   market_source,adjust_type,created_at)
SELECT DISTINCT b.owner_id,b.pool_id,b.horizon_days,n.candidate_version_id,
       b.account_id,b.market_source,b.adjust_type,b.created_at
FROM ml_stock_pool_rollout_accounts b
JOIN ml_stock_pool_rollout_nav_snapshots n
  ON n.owner_id=b.owner_id AND n.pool_id=b.pool_id
 AND n.horizon_days=b.horizon_days AND n.account_id=b.account_id
WHERE n.candidate_version_id IS NOT NULL
  AND n.candidate_version_id<>b.candidate_version_id
  AND NOT EXISTS (
    SELECT 1 FROM ml_stock_pool_rollout_accounts x
    WHERE x.owner_id=b.owner_id AND x.pool_id=b.pool_id
      AND x.horizon_days=b.horizon_days
      AND x.candidate_version_id=n.candidate_version_id
  );

SET @stock1_rekey_binding = IF(
  (SELECT COUNT(*) FROM information_schema.key_column_usage
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_rollout_accounts'
     AND constraint_name='PRIMARY' AND column_name='id') = 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts DROP PRIMARY KEY, ADD PRIMARY KEY(id)',
  'SELECT 1'
);
PREPARE stock1_rekey_binding_stmt FROM @stock1_rekey_binding;
EXECUTE stock1_rekey_binding_stmt;
DEALLOCATE PREPARE stock1_rekey_binding_stmt;

SET @stock1_add_candidate_unique = IF(
  (SELECT COUNT(*) FROM information_schema.statistics
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_rollout_accounts'
     AND index_name='uq_pool_rollout_candidate') = 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts ADD UNIQUE KEY uq_pool_rollout_candidate(owner_id,pool_id,horizon_days,candidate_version_id)',
  'SELECT 1'
);
PREPARE stock1_add_candidate_unique_stmt FROM @stock1_add_candidate_unique;
EXECUTE stock1_add_candidate_unique_stmt;
DEALLOCATE PREPARE stock1_add_candidate_unique_stmt;

SET @stock1_add_model_version_identity = IF(
  (SELECT COUNT(*) FROM information_schema.statistics
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_model_versions'
     AND index_name='uq_pool_model_version_identity') = 0,
  'ALTER TABLE ml_stock_pool_model_versions ADD UNIQUE KEY uq_pool_model_version_identity(owner_id,pool_id,horizon_days,id)',
  'SELECT 1'
);
PREPARE stock1_add_model_version_identity_stmt FROM @stock1_add_model_version_identity;
EXECUTE stock1_add_model_version_identity_stmt;
DEALLOCATE PREPARE stock1_add_model_version_identity_stmt;

SET @stock1_add_candidate_account_unique = IF(
  (SELECT COUNT(*) FROM information_schema.statistics
   WHERE table_schema=DATABASE() AND table_name='ml_stock_pool_rollout_accounts'
     AND index_name='uq_pool_rollout_candidate_account') = 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts ADD UNIQUE KEY uq_pool_rollout_candidate_account(owner_id,pool_id,horizon_days,candidate_version_id,account_id)',
  'SELECT 1'
);
PREPARE stock1_add_candidate_account_unique_stmt FROM @stock1_add_candidate_account_unique;
EXECUTE stock1_add_candidate_account_unique_stmt;
DEALLOCATE PREPARE stock1_add_candidate_account_unique_stmt;

SET @stock1_add_candidate_fk = IF(
  (SELECT COUNT(*) FROM information_schema.referential_constraints
   WHERE constraint_schema=DATABASE() AND constraint_name='fk_pool_rollout_candidate') = 0,
  'ALTER TABLE ml_stock_pool_rollout_accounts ADD CONSTRAINT fk_pool_rollout_candidate FOREIGN KEY(owner_id,pool_id,horizon_days,candidate_version_id) REFERENCES ml_stock_pool_model_versions(owner_id,pool_id,horizon_days,id) ON DELETE RESTRICT',
  'SELECT 1'
);
PREPARE stock1_add_candidate_fk_stmt FROM @stock1_add_candidate_fk;
EXECUTE stock1_add_candidate_fk_stmt;
DEALLOCATE PREPARE stock1_add_candidate_fk_stmt;

SET @stock1_add_nav_binding_fk = IF(
  (SELECT COUNT(*) FROM information_schema.referential_constraints
   WHERE constraint_schema=DATABASE() AND constraint_name='fk_pool_rollout_nav_binding') = 0,
  'ALTER TABLE ml_stock_pool_rollout_nav_snapshots ADD CONSTRAINT fk_pool_rollout_nav_binding FOREIGN KEY(owner_id,pool_id,horizon_days,candidate_version_id,account_id) REFERENCES ml_stock_pool_rollout_accounts(owner_id,pool_id,horizon_days,candidate_version_id,account_id) ON DELETE RESTRICT',
  'SELECT 1'
);
PREPARE stock1_add_nav_binding_fk_stmt FROM @stock1_add_nav_binding_fk;
EXECUTE stock1_add_nav_binding_fk_stmt;
DEALLOCATE PREPARE stock1_add_nav_binding_fk_stmt;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0018_v1_2_1_candidate_scoped_rollout_accounts', REPEAT('0',64));
