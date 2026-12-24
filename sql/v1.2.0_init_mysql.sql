-- Stock1 V1.2.0 MySQL 8.0.16+ initialization (CHECK constraints enforced). Run against an empty app database.
-- Credentials and CREATE DATABASE are intentionally omitted.
SET NAMES utf8mb4;
SET time_zone = '+00:00';

-- Core market-data and collection tables (MySQL equivalents of ashare.database.Base).
CREATE TABLE IF NOT EXISTS stocks (
 code VARCHAR(10) NOT NULL PRIMARY KEY,
 name VARCHAR(50) NOT NULL,
 market VARCHAR(10) NOT NULL DEFAULT '',
 industry VARCHAR(50) NOT NULL DEFAULT '',
 board VARCHAR(30) NULL,
 industry_classification VARCHAR(50) NULL,
 listing_date DATE NULL,
 delisting_date DATE NULL,
 listing_status VARCHAR(20) NOT NULL DEFAULT 'unknown',
 source VARCHAR(30) NULL,
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS stock_pools (
 id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 name VARCHAR(100) NOT NULL UNIQUE,
 description TEXT NULL,
 pool_type VARCHAR(20) NOT NULL DEFAULT 'manual',
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS stock_pool_items (
 id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 pool_id INT NOT NULL,
 code VARCHAR(10) NOT NULL,
 added_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 notes TEXT NULL,
 UNIQUE KEY uq_stock_pool_code(pool_id,code),
 KEY idx_stock_pool_items_code(code),
 CONSTRAINT fk_stock_pool_items_pool FOREIGN KEY(pool_id) REFERENCES stock_pools(id) ON DELETE CASCADE,
 CONSTRAINT fk_stock_pool_items_stock FOREIGN KEY(code) REFERENCES stocks(code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS daily_bars (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 code VARCHAR(10) NOT NULL,
 trade_date DATE NOT NULL,
 open DOUBLE NOT NULL,
 high DOUBLE NOT NULL,
 low DOUBLE NOT NULL,
 close DOUBLE NOT NULL,
 volume DOUBLE NOT NULL,
 amount DOUBLE NOT NULL DEFAULT 0,
 preclose DOUBLE NULL,
 turn DOUBLE NULL,
 tradestatus INT NULL,
 pct_chg DOUBLE NULL,
 pe_ttm DOUBLE NULL,
 pb_mrq DOUBLE NULL,
 ps_ttm DOUBLE NULL,
 pcf_ncf_ttm DOUBLE NULL,
 is_st INT NULL,
 source VARCHAR(30) NOT NULL DEFAULT 'unknown',
 adjust_type VARCHAR(10) NOT NULL DEFAULT 'qfq',
 collected_at DATETIME(6) NULL,
 quality_status VARCHAR(20) NOT NULL DEFAULT 'pending',
 UNIQUE KEY uq_daily_bars_identity(code,trade_date,adjust_type,source),
 KEY idx_daily_code_date(code,trade_date),
 KEY idx_daily_bars_coverage(trade_date,source,adjust_type,code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS daily_price_limits (
 code VARCHAR(10) NOT NULL,
 trade_date DATE NOT NULL,
 source VARCHAR(30) NOT NULL,
 upper_limit DECIMAL(12,4) NOT NULL,
 lower_limit DECIMAL(12,4) NOT NULL,
 security_status VARCHAR(16) NOT NULL,
 collected_at DATETIME(6) NOT NULL,
 PRIMARY KEY(code,trade_date,source),
 KEY idx_daily_price_limits_date_source(trade_date,source,code),
 CONSTRAINT ck_daily_price_limits_range CHECK(upper_limit > 0 AND lower_limit > 0 AND upper_limit >= lower_limit),
 CONSTRAINT ck_daily_price_limits_security_status CHECK(security_status IN ('active','suspended','delisted','unknown','no_limit'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS data_sources (
 source VARCHAR(30) NOT NULL PRIMARY KEY,
 provider VARCHAR(100) NOT NULL,
 enabled INT NOT NULL DEFAULT 1,
 status VARCHAR(20) NOT NULL DEFAULT 'unknown',
 last_success_at DATETIME(6) NULL,
 cooldown_until DATETIME(6) NULL,
 notes TEXT NULL,
 updated_at DATETIME(6) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS data_quality (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 code VARCHAR(10) NOT NULL,
 trade_date DATE NOT NULL,
 source VARCHAR(30) NOT NULL,
 adjust_type VARCHAR(10) NOT NULL,
 quality_status VARCHAR(20) NOT NULL,
 checks_json LONGTEXT NULL,
 issues_json LONGTEXT NULL,
 checked_at DATETIME(6) NULL DEFAULT CURRENT_TIMESTAMP(6),
 KEY idx_quality_code_date(code,trade_date),
 KEY idx_data_quality_coverage(trade_date,source,adjust_type,quality_status,code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS collect_tasks (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 task_type VARCHAR(30) NOT NULL,
 source VARCHAR(30) NOT NULL,
 adjust_type VARCHAR(8) NOT NULL DEFAULT 'qfq',
 status VARCHAR(20) NOT NULL DEFAULT 'pending',
 total_count INT NULL DEFAULT 0,
 success_count INT NULL DEFAULT 0,
 failed_count INT NULL DEFAULT 0,
 last_code VARCHAR(10) NULL,
 start_date DATE NULL,
 end_date DATE NULL,
 started_at DATETIME(6) NULL,
 finished_at DATETIME(6) NULL,
 error_message TEXT NULL,
 created_at DATETIME(6) NULL DEFAULT CURRENT_TIMESTAMP(6),
 worker_id VARCHAR(100) NULL,
 heartbeat_at DATETIME(6) NULL,
 lease_version INT NOT NULL DEFAULT 0,
 KEY idx_collect_tasks_status(status),
 KEY idx_collect_tasks_status_heartbeat(status,heartbeat_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS collect_task_items (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 task_id BIGINT NOT NULL,
 code VARCHAR(10) NOT NULL,
 status VARCHAR(20) NOT NULL DEFAULT 'pending',
 fetched_count INT NOT NULL DEFAULT 0,
 inserted_count INT NOT NULL DEFAULT 0,
 updated_count INT NOT NULL DEFAULT 0,
 error_message TEXT NULL,
 started_at DATETIME(6) NULL,
 finished_at DATETIME(6) NULL,
 created_at DATETIME(6) NOT NULL,
 updated_at DATETIME(6) NOT NULL,
 UNIQUE KEY uq_collect_task_code(task_id,code),
 KEY idx_task_items_task_status(task_id,status),
 KEY idx_task_items_code(code),
 CONSTRAINT fk_collect_task_items_task FOREIGN KEY(task_id) REFERENCES collect_tasks(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS collect_logs (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 task_id BIGINT NULL,
 level VARCHAR(20) NOT NULL,
 source VARCHAR(30) NULL,
 code VARCHAR(10) NULL,
 message LONGTEXT NOT NULL,
 created_at DATETIME(6) NULL DEFAULT CURRENT_TIMESTAMP(6),
 KEY idx_collect_logs_task_id_id(task_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS trade_calendar (
 id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 market VARCHAR(10) NOT NULL,
 trade_date DATE NOT NULL,
 is_open INT NOT NULL,
 source VARCHAR(30) NULL,
 updated_at DATETIME(6) NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_trade_calendar_market_date(market,trade_date),
 KEY idx_trade_calendar_open_date(is_open,trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


CREATE TABLE IF NOT EXISTS financial_statement_snapshots (
 code VARCHAR(10) NOT NULL,
 report_period DATE NOT NULL,
 ann_date DATE NOT NULL,
 source VARCHAR(30) NOT NULL,
 roe DOUBLE NULL,
 debt_to_assets DOUBLE NULL,
 revenue_growth DOUBLE NULL,
 profit_growth DOUBLE NULL,
 gross_margin DOUBLE NULL,
 current_ratio DOUBLE NULL,
 quick_ratio DOUBLE NULL,
 operating_cashflow_to_revenue DOUBLE NULL,
 eps DOUBLE NULL,
 bps DOUBLE NULL,
 total_revenue DOUBLE NULL,
 net_profit_parent DOUBLE NULL,
 total_assets DOUBLE NULL,
 total_liabilities DOUBLE NULL,
 collected_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 PRIMARY KEY(code,report_period,ann_date,source),
 KEY idx_financial_snapshot_asof(code,ann_date,report_period),
 KEY idx_financial_snapshot_period(report_period,source,code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


CREATE TABLE IF NOT EXISTS schema_migrations (
 version VARCHAR(100) NOT NULL PRIMARY KEY,
 checksum CHAR(64) NOT NULL,
 applied_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 backup_path VARCHAR(1024) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS schema_migration_bootstrap (
 id INT NOT NULL PRIMARY KEY,
 backup_path VARCHAR(1024) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO schema_migrations(version,checksum) VALUES
 ('0001_stock_master',REPEAT('0',64)),('0002_market_data_base',REPEAT('0',64)),
 ('0003_collect_task_items',REPEAT('0',64)),('0004_collect_task_lease',REPEAT('0',64)),
 ('0005_collect_log_lookup',REPEAT('0',64)),('0006_daily_bar_market_fields',REPEAT('0',64)),
 ('0007_daily_valuation_fields',REPEAT('0',64)),('0008_market_coverage_indexes',REPEAT('0',64)),
 ('0009_paper_trading',REPEAT('0',64)),('0010_daily_price_limits',REPEAT('0',64)),
 ('0011_paper_execution_watermark',REPEAT('0',64)),('0012_paper_order_expiry',REPEAT('0',64)),
 ('0013_v1_2_0_accounts_and_ml',REPEAT('0',64));
INSERT IGNORE INTO schema_migration_bootstrap(id,backup_path) VALUES (1,'mysql-initialized-by-v1.2.0-sql');


CREATE TABLE IF NOT EXISTS app_users (
 id CHAR(36) NOT NULL PRIMARY KEY,
 email VARCHAR(254) NOT NULL,
 username VARCHAR(64) NOT NULL,
 password_hash VARCHAR(255) NOT NULL,
 role VARCHAR(20) NOT NULL DEFAULT 'user',
 is_active BOOLEAN NOT NULL DEFAULT TRUE,
 failed_login_count INT NOT NULL DEFAULT 0,
 locked_until DATETIME(6) NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_app_users_email(email),
 UNIQUE KEY uq_app_users_username(username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS app_sessions (
 id CHAR(36) NOT NULL PRIMARY KEY,
 user_id CHAR(36) NOT NULL,
 token_hash CHAR(64) NOT NULL,
 expires_at DATETIME(6) NOT NULL,
 revoked_at DATETIME(6) NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_app_sessions_token(token_hash),
 KEY ix_app_sessions_user_expiry(user_id, expires_at),
 CONSTRAINT fk_app_sessions_user FOREIGN KEY(user_id) REFERENCES app_users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS password_reset_tokens (
 id CHAR(36) NOT NULL PRIMARY KEY,
 user_id CHAR(36) NOT NULL,
 token_hash CHAR(64) NOT NULL,
 expires_at DATETIME(6) NOT NULL,
 used_at DATETIME(6) NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_password_reset_token_hash(token_hash),
 KEY ix_password_reset_user_expiry(user_id,expires_at),
 CONSTRAINT fk_password_reset_user FOREIGN KEY(user_id) REFERENCES app_users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS user_watchlists (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 user_id CHAR(36) NOT NULL,
 name VARCHAR(100) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_watchlist_user_name(user_id,name),
 CONSTRAINT fk_watchlist_user FOREIGN KEY(user_id) REFERENCES app_users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS user_watchlist_stocks (
 watchlist_id BIGINT UNSIGNED NOT NULL,
 stock_code VARCHAR(20) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 PRIMARY KEY(watchlist_id,stock_code),
 CONSTRAINT fk_watchlist_stock_list FOREIGN KEY(watchlist_id) REFERENCES user_watchlists(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS ml_model_versions (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 model_version VARCHAR(80) NOT NULL,
 algorithm VARCHAR(80) NOT NULL,
 target_definition VARCHAR(255) NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 train_start DATE NOT NULL,
 train_end DATE NOT NULL,
 metrics_json JSON NOT NULL,
 artifact_uri VARCHAR(512) NOT NULL,
 status VARCHAR(20) NOT NULL DEFAULT 'trained',
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_ml_model_version(model_version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS ml_stock_predictions (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 model_version_id BIGINT UNSIGNED NOT NULL,
 stock_code VARCHAR(20) NOT NULL,
 signal_date DATE NOT NULL,
 horizon_days SMALLINT UNSIGNED NOT NULL,
 upside_probability DECIMAL(8,7) NOT NULL,
 risk_score DECIMAL(8,4) NULL,
 explanation_json JSON NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_ml_prediction(model_version_id,stock_code,signal_date,horizon_days),
 KEY ix_ml_prediction_rank(signal_date,horizon_days,upside_probability),
 CONSTRAINT fk_ml_prediction_model FOREIGN KEY(model_version_id) REFERENCES ml_model_versions(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS paper_accounts (
 id CHAR(36) NOT NULL PRIMARY KEY,
 name VARCHAR(100) NOT NULL,
 currency CHAR(3) NOT NULL DEFAULT 'CNY',
 initial_cash DECIMAL(20,4) NOT NULL,
 cash_balance DECIMAL(20,4) NOT NULL,
 reserved_cash DECIMAL(20,4) NOT NULL DEFAULT 0,
 status VARCHAR(20) NOT NULL DEFAULT 'active',
 last_execution_date DATE NULL,
 version INT NOT NULL DEFAULT 1,
 created_at DATETIME(6) NOT NULL,
 updated_at DATETIME(6) NOT NULL,
 CONSTRAINT ck_paper_account_initial_cash CHECK(initial_cash > 0),
 CONSTRAINT ck_paper_account_available_cash CHECK(cash_balance >= reserved_cash AND reserved_cash >= 0),
 CONSTRAINT ck_paper_account_status CHECK(status IN ('active','disabled'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS paper_orders (
 id CHAR(36) NOT NULL PRIMARY KEY,
 account_id CHAR(36) NOT NULL,
 client_order_id VARCHAR(128) NOT NULL,
 code VARCHAR(10) NOT NULL,
 side VARCHAR(8) NOT NULL,
 order_type VARCHAR(8) NOT NULL,
 quantity INT NOT NULL,
 limit_price DECIMAL(20,4) NULL,
 expires_on DATE NULL,
 status VARCHAR(20) NOT NULL,
 filled_quantity INT NOT NULL DEFAULT 0,
 average_fill_price DECIMAL(20,4) NOT NULL DEFAULT 0,
 cumulative_fees DECIMAL(20,4) NOT NULL DEFAULT 0,
 reserved_amount DECIMAL(20,4) NOT NULL DEFAULT 0,
 reason TEXT NOT NULL,
 reject_reason TEXT NULL,
 market_snapshot_id VARCHAR(128) NULL,
 version INT NOT NULL DEFAULT 1,
 created_at DATETIME(6) NOT NULL,
 updated_at DATETIME(6) NOT NULL,
 UNIQUE KEY uq_paper_order_client_id(account_id,client_order_id),
 KEY idx_paper_orders_account_created(account_id,created_at),
 KEY idx_paper_orders_account_status(account_id,status),
 KEY idx_paper_orders_status_expiry(status,expires_on),
 CONSTRAINT fk_paper_order_account FOREIGN KEY(account_id) REFERENCES paper_accounts(id) ON DELETE RESTRICT,
 CONSTRAINT ck_paper_order_side CHECK(side IN ('buy','sell')),
 CONSTRAINT ck_paper_order_type CHECK(order_type IN ('limit','market')),
 CONSTRAINT ck_paper_order_quantity CHECK(quantity > 0 AND filled_quantity >= 0 AND filled_quantity <= quantity),
 CONSTRAINT ck_paper_order_status CHECK(status IN ('pending','partially_filled','filled','cancelled','rejected','expired')),
 CONSTRAINT ck_paper_order_limit_price CHECK((order_type='limit' AND limit_price > 0) OR (order_type='market' AND limit_price IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS paper_fills (
 id CHAR(36) NOT NULL PRIMARY KEY,
 account_id CHAR(36) NOT NULL,
 order_id CHAR(36) NOT NULL,
 idempotency_key VARCHAR(128) NOT NULL UNIQUE,
 code VARCHAR(10) NOT NULL,
 side VARCHAR(8) NOT NULL,
 trade_date DATE NOT NULL,
 quantity INT NOT NULL,
 price DECIMAL(20,4) NOT NULL,
 gross_amount DECIMAL(20,4) NOT NULL,
 commission DECIMAL(20,4) NOT NULL,
 stamp_duty DECIMAL(20,4) NOT NULL,
 transfer_fee DECIMAL(20,4) NOT NULL,
 slippage DECIMAL(20,4) NOT NULL,
 net_cash_change DECIMAL(20,4) NOT NULL,
 market_snapshot_id VARCHAR(128) NULL,
 created_at DATETIME(6) NOT NULL,
 KEY idx_paper_fills_account_date(account_id,trade_date),
 KEY idx_paper_fills_order(order_id,created_at),
 CONSTRAINT fk_paper_fill_account FOREIGN KEY(account_id) REFERENCES paper_accounts(id) ON DELETE RESTRICT,
 CONSTRAINT fk_paper_fill_order FOREIGN KEY(order_id) REFERENCES paper_orders(id) ON DELETE RESTRICT,
 CONSTRAINT ck_paper_fill_side CHECK(side IN ('buy','sell')),
 CONSTRAINT ck_paper_fill_amounts CHECK(quantity > 0 AND price > 0 AND gross_amount > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS paper_ledger_entries (
 id CHAR(36) NOT NULL PRIMARY KEY,
 account_id CHAR(36) NOT NULL,
 idempotency_key VARCHAR(128) NOT NULL UNIQUE,
 event_type VARCHAR(32) NOT NULL,
 reference_id CHAR(36) NULL,
 amount DECIMAL(20,4) NOT NULL,
 balance_after DECIMAL(20,4) NOT NULL,
 created_at DATETIME(6) NOT NULL,
 KEY idx_paper_ledger_account_created(account_id,created_at),
 CONSTRAINT fk_paper_ledger_account FOREIGN KEY(account_id) REFERENCES paper_accounts(id) ON DELETE RESTRICT,
 CONSTRAINT ck_paper_ledger_amount CHECK(amount <> 0 AND balance_after >= 0),
 CONSTRAINT ck_paper_ledger_event CHECK(event_type IN ('deposit','withdrawal','buy_fill','sell_fill','buy_reservation','reservation_release','fee_adjustment','corporate_action'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS paper_positions (
 account_id CHAR(36) NOT NULL,
 code VARCHAR(10) NOT NULL,
 quantity INT NOT NULL DEFAULT 0,
 sellable_quantity INT NOT NULL DEFAULT 0,
 average_cost DECIMAL(20,4) NOT NULL DEFAULT 0,
 version INT NOT NULL DEFAULT 1,
 updated_at DATETIME(6) NOT NULL,
 PRIMARY KEY(account_id,code),
 CONSTRAINT fk_paper_position_account FOREIGN KEY(account_id) REFERENCES paper_accounts(id) ON DELETE RESTRICT,
 CONSTRAINT ck_paper_position_quantity CHECK(quantity >= 0 AND sellable_quantity >= 0 AND sellable_quantity <= quantity),
 CONSTRAINT ck_paper_position_cost CHECK(average_cost >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS app_user_paper_accounts (
 user_id CHAR(36) NOT NULL,
 account_id CHAR(36) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 PRIMARY KEY(user_id,account_id),
 UNIQUE KEY uq_app_user_paper_account(account_id),
 CONSTRAINT fk_user_paper_owner FOREIGN KEY(user_id) REFERENCES app_users(id) ON DELETE CASCADE,
 CONSTRAINT fk_user_paper_account FOREIGN KEY(account_id) REFERENCES paper_accounts(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- V1.3.0 owner-scoped stock-pool model training task history.
CREATE TABLE IF NOT EXISTS stock_pool_training_tasks (
    id BIGINT NOT NULL AUTO_INCREMENT,
    owner_id VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL,
    source VARCHAR(30) NOT NULL,
    adjust_type VARCHAR(8) NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    horizon INT NOT NULL,
    stock_pool_id CHAR(16) NOT NULL,
    request_json LONGTEXT NOT NULL,
    result_json LONGTEXT NULL,
    error_code VARCHAR(80) NULL,
    created_at DATETIME(6) NOT NULL,
    started_at DATETIME(6) NOT NULL,
    finished_at DATETIME(6) NULL,
    heartbeat_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    KEY idx_stock_pool_training_owner_created (owner_id, created_at),
    KEY idx_stock_pool_training_status_created (status, created_at),
    CONSTRAINT ck_stock_pool_training_task_status
        CHECK (status IN ('running','succeeded','failed')),
    CONSTRAINT ck_stock_pool_training_task_dates CHECK (start_date < end_date),
    CONSTRAINT ck_stock_pool_training_task_horizon CHECK (horizon BETWEEN 1 AND 60)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0033_v1_3_0_stock_pool_training_tasks', REPEAT('0', 64));
