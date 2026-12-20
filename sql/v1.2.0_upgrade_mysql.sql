-- Stock1 V1.2.0 incremental MySQL schema upgrade.
-- Run once against the existing V1.1.0 MySQL application database before
-- starting the V1.2.0 service. All CREATE statements are idempotent.
-- This script adds account, watchlist and ML registry tables only; it does
-- not recreate or delete existing market or paper-trading data.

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

CREATE TABLE IF NOT EXISTS app_user_paper_accounts (
 user_id CHAR(36) NOT NULL,
 account_id CHAR(36) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 PRIMARY KEY(user_id,account_id),
 UNIQUE KEY uq_app_user_paper_account(account_id),
 CONSTRAINT fk_user_paper_owner FOREIGN KEY(user_id) REFERENCES app_users(id) ON DELETE CASCADE,
 CONSTRAINT fk_user_paper_account FOREIGN KEY(account_id) REFERENCES paper_accounts(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0013_v1_2_0_accounts_and_ml', REPEAT('0', 64));
