-- Stock1 V1.2.0 MySQL 8.0+ initialization. Run against an empty app database.
-- Credentials and CREATE DATABASE are intentionally omitted.
SET NAMES utf8mb4;
SET time_zone = '+00:00';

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
