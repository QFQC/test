-- Stock1 V1.2.1 model lifecycle schema. Apply once to an existing V1.2.0 MySQL 8 database.
-- No market, account, or paper-trading rows are modified.
CREATE TABLE IF NOT EXISTS ml_stock_pool_model_versions (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 owner_id CHAR(36) NOT NULL,
 pool_id CHAR(16) NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 model_version VARCHAR(120) NOT NULL,
 artifact_path VARCHAR(512) NOT NULL,
 artifact_sha256 CHAR(64) NOT NULL,
 evaluation_json JSON NOT NULL,
 closed_trades INT UNSIGNED NOT NULL,
 state VARCHAR(20) NOT NULL DEFAULT 'candidate',
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_pool_model_version(owner_id,pool_id,horizon_days,model_version),
 KEY ix_pool_model_state(owner_id,pool_id,horizon_days,state,created_at),
 CONSTRAINT ck_pool_model_state CHECK(state IN ('candidate','champion','previous','rejected','rolled_back'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS ml_stock_pool_model_lifecycle (
 owner_id CHAR(36) NOT NULL,
 pool_id CHAR(16) NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 champion_version_id BIGINT UNSIGNED NULL,
 previous_version_id BIGINT UNSIGNED NULL,
 candidate_version_id BIGINT UNSIGNED NULL,
 rollout_state VARCHAR(20) NOT NULL DEFAULT 'inactive',
 rollout_started_at DATETIME(6) NULL,
 version BIGINT UNSIGNED NOT NULL DEFAULT 0,
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
 PRIMARY KEY(owner_id,pool_id,horizon_days),
 KEY ix_pool_lifecycle_champion(champion_version_id),
 KEY ix_pool_lifecycle_candidate(candidate_version_id),
 CONSTRAINT fk_pool_lifecycle_champion FOREIGN KEY(champion_version_id) REFERENCES ml_stock_pool_model_versions(id),
 CONSTRAINT fk_pool_lifecycle_previous FOREIGN KEY(previous_version_id) REFERENCES ml_stock_pool_model_versions(id),
 CONSTRAINT fk_pool_lifecycle_candidate FOREIGN KEY(candidate_version_id) REFERENCES ml_stock_pool_model_versions(id),
 CONSTRAINT ck_pool_lifecycle_state CHECK(rollout_state IN ('inactive','shadow','active','rolled_back','safe_disabled'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS ml_stock_pool_model_audit (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 owner_id CHAR(36) NOT NULL,
 pool_id CHAR(16) NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 action VARCHAR(30) NOT NULL,
 from_version_id BIGINT UNSIGNED NULL,
 to_version_id BIGINT UNSIGNED NULL,
 reason VARCHAR(1000) NOT NULL,
 snapshot_json JSON NOT NULL,
 idempotency_key CHAR(64) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_pool_model_audit_idempotency(owner_id,idempotency_key),
 KEY ix_pool_model_audit_lookup(owner_id,pool_id,horizon_days,created_at),
 CONSTRAINT fk_pool_model_audit_from FOREIGN KEY(from_version_id) REFERENCES ml_stock_pool_model_versions(id),
 CONSTRAINT fk_pool_model_audit_to FOREIGN KEY(to_version_id) REFERENCES ml_stock_pool_model_versions(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0014_v1_2_1_model_lifecycle', REPEAT('0',64));


-- Explicitly bind one paper account to exactly one owner/pool/horizon rollout.
-- The composite FK guarantees that the account belongs to the stated user.
CREATE TABLE IF NOT EXISTS ml_stock_pool_rollout_accounts (
 owner_id CHAR(36) NOT NULL,
 pool_id CHAR(16) NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 account_id CHAR(36) NOT NULL,
 market_source VARCHAR(30) NOT NULL DEFAULT 'baostock',
 adjust_type VARCHAR(10) NOT NULL DEFAULT 'qfq',
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 PRIMARY KEY(owner_id,pool_id,horizon_days),
 UNIQUE KEY uq_pool_rollout_account(account_id),
 KEY ix_pool_rollout_account_owner(owner_id,account_id),
 CONSTRAINT fk_pool_rollout_lifecycle FOREIGN KEY(owner_id,pool_id,horizon_days)
   REFERENCES ml_stock_pool_model_lifecycle(owner_id,pool_id,horizon_days) ON DELETE CASCADE,
 CONSTRAINT fk_pool_rollout_account_owner FOREIGN KEY(owner_id,account_id)
   REFERENCES app_user_paper_accounts(user_id,account_id) ON DELETE RESTRICT,
 CONSTRAINT fk_pool_rollout_account FOREIGN KEY(account_id)
   REFERENCES paper_accounts(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0015_v1_2_1_rollout_account_binding', REPEAT('0',64));
