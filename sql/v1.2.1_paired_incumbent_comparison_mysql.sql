-- Stock1 V1.2.1 paired incumbent comparison evidence schema.
-- Apply after 0019_v1_2_1_promotion_observation. No accounts or trades are created.
CREATE TABLE IF NOT EXISTS ml_stock_pool_paired_comparison_runs (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 owner_id CHAR(36) NOT NULL,
 pool_id CHAR(16) NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 candidate_version_id BIGINT UNSIGNED NOT NULL,
 incumbent_version_id BIGINT UNSIGNED NOT NULL,
 common_start_date DATE NOT NULL,
 initial_cash DECIMAL(20,4) NOT NULL,
 market_source VARCHAR(30) NOT NULL,
 signal_adjust_type VARCHAR(10) NOT NULL,
 nav_adjust_type VARCHAR(10) NOT NULL DEFAULT 'none',
 execution_fingerprint CHAR(64) NOT NULL,
 idempotency_key CHAR(64) NOT NULL,
 status VARCHAR(20) NOT NULL DEFAULT 'preparing',
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_pair_run_candidate(owner_id,pool_id,horizon_days,candidate_version_id),
 UNIQUE KEY uq_pair_run_idempotency(owner_id,idempotency_key),
 UNIQUE KEY uq_pair_run_scope(id,owner_id,pool_id,horizon_days),
 KEY ix_pair_run_incumbent(owner_id,pool_id,horizon_days,incumbent_version_id,status),
 CONSTRAINT fk_pair_run_lifecycle FOREIGN KEY(owner_id,pool_id,horizon_days)
   REFERENCES ml_stock_pool_model_lifecycle(owner_id,pool_id,horizon_days) ON DELETE RESTRICT,
 CONSTRAINT fk_pair_run_candidate_version FOREIGN KEY(owner_id,pool_id,horizon_days,candidate_version_id)
   REFERENCES ml_stock_pool_model_versions(owner_id,pool_id,horizon_days,id) ON DELETE RESTRICT,
 CONSTRAINT fk_pair_run_incumbent_version FOREIGN KEY(owner_id,pool_id,horizon_days,incumbent_version_id)
   REFERENCES ml_stock_pool_model_versions(owner_id,pool_id,horizon_days,id) ON DELETE RESTRICT,
 CONSTRAINT ck_pair_run_distinct_versions CHECK(candidate_version_id <> incumbent_version_id),
 CONSTRAINT ck_pair_run_initial_cash CHECK(initial_cash > 0),
 CONSTRAINT ck_pair_run_status CHECK(status IN ('preparing','running','paused','completed','rolled_back','failed'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS ml_stock_pool_paired_comparison_accounts (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 comparison_run_id BIGINT UNSIGNED NOT NULL,
 owner_id CHAR(36) NOT NULL,
 pool_id CHAR(16) NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 role VARCHAR(12) NOT NULL,
 model_version_id BIGINT UNSIGNED NOT NULL,
 account_id CHAR(36) NOT NULL,
 initial_cash DECIMAL(20,4) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_pair_account_role(comparison_run_id,role),
 UNIQUE KEY uq_pair_account(account_id),
 UNIQUE KEY uq_pair_account_run_model(comparison_run_id,model_version_id),
 UNIQUE KEY uq_pair_account_run_account(comparison_run_id,account_id),
 UNIQUE KEY uq_pair_account_run_role_account(comparison_run_id,role,account_id),
 CONSTRAINT fk_pair_account_run_scope FOREIGN KEY(comparison_run_id,owner_id,pool_id,horizon_days)
   REFERENCES ml_stock_pool_paired_comparison_runs(id,owner_id,pool_id,horizon_days) ON DELETE RESTRICT,
 CONSTRAINT fk_pair_account_owner FOREIGN KEY(owner_id,account_id)
   REFERENCES app_user_paper_accounts(user_id,account_id) ON DELETE RESTRICT,
 CONSTRAINT fk_pair_account_account FOREIGN KEY(account_id)
   REFERENCES paper_accounts(id) ON DELETE RESTRICT,
 CONSTRAINT fk_pair_account_model_version FOREIGN KEY(owner_id,pool_id,horizon_days,model_version_id)
   REFERENCES ml_stock_pool_model_versions(owner_id,pool_id,horizon_days,id) ON DELETE RESTRICT,
 CONSTRAINT ck_pair_account_role CHECK(role IN ('candidate','incumbent')),
 CONSTRAINT ck_pair_account_initial_cash CHECK(initial_cash > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS ml_stock_pool_paired_comparison_nav (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 comparison_run_id BIGINT UNSIGNED NOT NULL,
 trade_date DATE NOT NULL,
 candidate_role VARCHAR(12) NOT NULL DEFAULT 'candidate',
 candidate_account_id CHAR(36) NOT NULL,
 incumbent_role VARCHAR(12) NOT NULL DEFAULT 'incumbent',
 incumbent_account_id CHAR(36) NOT NULL,
 candidate_cash DECIMAL(20,4) NOT NULL,
 candidate_market_value DECIMAL(20,4) NOT NULL,
 candidate_nav DECIMAL(20,4) NOT NULL,
 incumbent_cash DECIMAL(20,4) NOT NULL,
 incumbent_market_value DECIMAL(20,4) NOT NULL,
 incumbent_nav DECIMAL(20,4) NOT NULL,
 execution_fingerprint CHAR(64) NOT NULL,
 candidate_input_sha256 CHAR(64) NOT NULL,
 incumbent_input_sha256 CHAR(64) NOT NULL,
 candidate_ledger_sha256 CHAR(64) NOT NULL,
 incumbent_ledger_sha256 CHAR(64) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_pair_nav_run_day(comparison_run_id,trade_date),
 KEY ix_pair_nav_candidate_account(candidate_account_id,trade_date),
 KEY ix_pair_nav_incumbent_account(incumbent_account_id,trade_date),
 CONSTRAINT fk_pair_nav_run FOREIGN KEY(comparison_run_id)
   REFERENCES ml_stock_pool_paired_comparison_runs(id) ON DELETE RESTRICT,
 CONSTRAINT fk_pair_nav_candidate_binding FOREIGN KEY(comparison_run_id,candidate_role,candidate_account_id)
   REFERENCES ml_stock_pool_paired_comparison_accounts(comparison_run_id,role,account_id) ON DELETE RESTRICT,
 CONSTRAINT fk_pair_nav_incumbent_binding FOREIGN KEY(comparison_run_id,incumbent_role,incumbent_account_id)
   REFERENCES ml_stock_pool_paired_comparison_accounts(comparison_run_id,role,account_id) ON DELETE RESTRICT,
 CONSTRAINT ck_pair_nav_distinct_accounts CHECK(candidate_account_id <> incumbent_account_id),
 CONSTRAINT ck_pair_nav_roles CHECK(candidate_role='candidate' AND incumbent_role='incumbent'),
 CONSTRAINT ck_pair_nav_values CHECK(
   candidate_cash >= 0 AND candidate_market_value >= 0 AND candidate_nav > 0
   AND incumbent_cash >= 0 AND incumbent_market_value >= 0 AND incumbent_nav > 0
 )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0020_v1_2_1_paired_incumbent_comparison', REPEAT('0',64));
