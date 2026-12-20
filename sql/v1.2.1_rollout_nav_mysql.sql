-- V1.2.1 verified daily mark-to-market evidence for model shadow rollouts.
CREATE TABLE IF NOT EXISTS ml_stock_pool_rollout_nav_snapshots (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 owner_id CHAR(36) NOT NULL,
 pool_id CHAR(16) NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 candidate_version_id BIGINT UNSIGNED NOT NULL,
 account_id CHAR(36) NOT NULL,
 trade_date DATE NOT NULL,
 cash_balance DECIMAL(20,4) NOT NULL,
 market_value DECIMAL(20,4) NOT NULL,
 nav DECIMAL(20,4) NOT NULL,
 source VARCHAR(30) NOT NULL,
 adjust_type VARCHAR(10) NOT NULL,
 input_sha256 CHAR(64) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_pool_rollout_nav_day(owner_id,pool_id,horizon_days,candidate_version_id,trade_date),
 KEY ix_pool_rollout_nav_account(account_id,trade_date),
 CONSTRAINT fk_pool_rollout_nav_lifecycle FOREIGN KEY(owner_id,pool_id,horizon_days)
   REFERENCES ml_stock_pool_model_lifecycle(owner_id,pool_id,horizon_days) ON DELETE CASCADE,
 CONSTRAINT fk_pool_rollout_nav_candidate FOREIGN KEY(candidate_version_id)
   REFERENCES ml_stock_pool_model_versions(id) ON DELETE RESTRICT,
 CONSTRAINT fk_pool_rollout_nav_account FOREIGN KEY(account_id)
   REFERENCES paper_accounts(id) ON DELETE RESTRICT,
 CONSTRAINT ck_pool_rollout_nav_values CHECK(cash_balance >= 0 AND market_value >= 0 AND nav > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0016_v1_2_1_rollout_nav_snapshots', REPEAT('0',64));
