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
 user_id CHAR(36) NOT NULL,
 name VARCHAR(100) NOT NULL,
 initial_cash DECIMAL(20,4) NOT NULL,
 available_cash DECIMAL(20,4) NOT NULL,
 frozen_cash DECIMAL(20,4) NOT NULL DEFAULT 0,
 status VARCHAR(20) NOT NULL DEFAULT 'active',
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 KEY ix_paper_accounts_user(user_id),
 CONSTRAINT fk_paper_account_user FOREIGN KEY(user_id) REFERENCES app_users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS paper_orders (
 id CHAR(36) NOT NULL PRIMARY KEY,
 account_id CHAR(36) NOT NULL,
 client_order_id VARCHAR(128) NOT NULL,
 stock_code VARCHAR(20) NOT NULL,
 side VARCHAR(4) NOT NULL,
 quantity BIGINT UNSIGNED NOT NULL,
 limit_price DECIMAL(20,4) NOT NULL,
 filled_quantity BIGINT UNSIGNED NOT NULL DEFAULT 0,
 status VARCHAR(20) NOT NULL DEFAULT 'pending',
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_paper_order_client(account_id,client_order_id),
 KEY ix_paper_order_status(account_id,status),
 CONSTRAINT fk_paper_order_account FOREIGN KEY(account_id) REFERENCES paper_accounts(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS paper_trades (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 order_id CHAR(36) NOT NULL,
 trade_price DECIMAL(20,4) NOT NULL,
 trade_quantity BIGINT UNSIGNED NOT NULL,
 commission DECIMAL(20,4) NOT NULL DEFAULT 0,
 stamp_duty DECIMAL(20,4) NOT NULL DEFAULT 0,
 traded_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 KEY ix_paper_trade_order(order_id),
 CONSTRAINT fk_paper_trade_order FOREIGN KEY(order_id) REFERENCES paper_orders(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS paper_positions (
 account_id CHAR(36) NOT NULL,
 stock_code VARCHAR(20) NOT NULL,
 quantity BIGINT UNSIGNED NOT NULL DEFAULT 0,
 available_quantity BIGINT UNSIGNED NOT NULL DEFAULT 0,
 average_cost DECIMAL(20,4) NOT NULL DEFAULT 0,
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
 PRIMARY KEY(account_id,stock_code),
 CONSTRAINT fk_paper_position_account FOREIGN KEY(account_id) REFERENCES paper_accounts(id) ON DELETE CASCADE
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
